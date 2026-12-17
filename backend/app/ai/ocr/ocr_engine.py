import difflib
import os
import re
import threading
from pathlib import Path
import cv2
import time
import json
import numpy as np
from typing import Dict, Any, List, Tuple, Optional
from app.ai.utils.logger import get_logger
from app.ai.ocr.medical_postprocessor import MedicalVocabularyPostProcessor
from app.ai.preprocessing.preprocessing_pipeline import run_screen_preprocessing, run_preprocessing_pipeline
from app.ai.preprocessing.enhance import enhance_small_or_lowres_text

logger = get_logger(__name__)

# TrOCR, trained mostly on prescription lines, reads an age / sex ("28/m") as a dose ("28 mg"); PP-OCR keeps the
# shape but misreads the slash ("281m", "28|m"). A bare "<n> mg" whose other reading has that shape is the age / sex.
_DOSE_ONLY = re.compile(r"^\s*(\d{1,3})\s*mg\s*$", re.IGNORECASE)
_AGE_SEX_READ = re.compile(r"^\s*(\d{1,3})\s*[/1lI|\\]\s*([mfMF])\s*$")

class RegionClassifier:
    """
    Modular classifier for determining if a cropped text region is 'printed' or 'handwritten'.
    Document-agnostic: Analyzes connected component variance, baseline drift, and recognition confidence.
    """
    def __init__(self, variance_threshold: float = 0.40):
        self.variance_threshold = variance_threshold

    def classify(self, crop: np.ndarray, base_score: float = 1.0, rapid_text: str = "") -> str:
        if crop is None or crop.size == 0:
            return 'printed'
        
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if len(crop.shape) == 3 else crop
        h, w = gray.shape[:2]
        if h < 10 or w < 15:
            return 'printed'

        # 1. Binarize crop to find stroke components
        _, thresh = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            return 'printed'

        # 2. Analyze component heights and vertical baseline positions
        heights = []
        bottoms = []
        for c in contours:
            cx, cy, cw, ch = cv2.boundingRect(c)
            if ch > h * 0.25 and cw > 3:
                heights.append(ch)
                bottoms.append(cy + ch)

        if len(heights) < 3:
            h_std = 0.0
            b_std = 0.0
        else:
            h_std = float(np.std(heights)) / (float(np.mean(heights)) + 1e-5)
            b_std = float(np.std(bottoms)) / float(h)

        # Document-agnostic classification:
        # - Printed typography: low baseline drift (b_std < 0.12), uniform heights (h_std < 0.35)
        # - Organic handwriting: wandering baselines (b_std > 0.12), height variance (h_std > 0.38)
        # - Strong RapidOCR printed score (> 0.70) reliably rules out handwriting unless baseline drift is extreme
        is_handwritten = False
        if base_score < 0.60 and (h_std > 0.28 or b_std > 0.09):
            is_handwritten = True
        elif base_score < 0.75 and (h_std > 0.38 or b_std > 0.14):
            is_handwritten = True
        elif h_std > 0.48 and b_std > 0.18:
            is_handwritten = True

        return 'handwritten' if is_handwritten else 'printed'


# Fitted on the gold pages (no group got worse): see docs/HTR_TRAINING.md
SEPARATE_GAP_HEIGHTS = 2.0
SAME_ROW_OVERLAP = 0.9
# A short TrOCR reading this unsure that PP-OCR does not support was almost never right on held-out crops; longer
# unsure lines are usually mostly right, so they stay in the text for word-level review
UNREAD_TROCR_CONF = 0.35
UNREAD_READER_AGREEMENT = 0.5
UNREAD_MAX_WORDS = 2
UNREAD_RAPID_CONF = 0.8
# A straightened line replaces the original crop's reading only when the recogniser is this much more confident
STRAIGHTENED_MARGIN = 0.02


def unsupported_reading(trocr_text: str, trocr_conf: float, rapid_text: str, rapid_conf: float = 0.0) -> bool:
    """True for a short, low-confidence TrOCR reading neither confirmed nor contested with confidence by PP-OCR."""
    if not trocr_text or trocr_conf >= UNREAD_TROCR_CONF or rapid_conf >= UNREAD_RAPID_CONF \
            or len(trocr_text.split()) > UNREAD_MAX_WORDS:
        return False
    return difflib.SequenceMatcher(a=trocr_text.lower(), b=(rapid_text or '').lower()).ratio() < UNREAD_READER_AGREEMENT


class ReadingOrderRebuilder:
    """
    2D geometric reading-order reconstruction engine.
    Clusters bounding boxes into lines via vertical overlap and sorts horizontally,
    rebuilding human reading order for forms, multi-column sections, tables, and notes.
    """
    def __init__(self, vertical_overlap_ratio: float = 0.45):
        self.vertical_overlap_ratio = vertical_overlap_ratio

    @staticmethod
    def _split_separate_blocks(line: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
        """
        Handwriting far apart that only roughly shares a height is separate text (side notes, scattered columns),
        not one line. Printed rows stay whole, as do cells that line up exactly (tables).
        """
        rows = [[line[0]]]
        for b in line[1:]:
            prev = rows[-1][-1]
            top, bottom = max(prev['_ymin'], b['_ymin']), min(prev['_ymax'], b['_ymax'])
            union = max(prev['_ymax'], b['_ymax']) - min(prev['_ymin'], b['_ymin'])
            aligned = union > 0 and max(0.0, bottom - top) / union >= SAME_ROW_OVERLAP
            far = b['_xmin'] - prev['_xmax'] > SEPARATE_GAP_HEIGHTS * max(prev['_h'], b['_h'])
            if b.get('_after_separator') or (far and not aligned and 'handwritten' in (prev.get('source'), b.get('source'))):
                rows.append([b])
            else:
                rows[-1].append(b)
        return rows

    @staticmethod
    def _unstack(row: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
        """Handwritten blocks of one row that sit over each other horizontally are lines of a list, not one line."""
        def stacked(a, b):
            if 'handwritten' not in (a.get('source'), b.get('source')):
                return False
            shared = min(a['_xmax'], b['_xmax']) - max(a['_xmin'], b['_xmin'])
            (_, a_top, _, a_bottom), (_, b_top, _, b_bottom) = a['bbox'], b['bbox']
            level = min(a_bottom, b_bottom) - max(a_top, b_top)
            return shared > 0.5 * min(a['_xmax'] - a['_xmin'], b['_xmax'] - b['_xmin']) \
                and level < 0.7 * min(a_bottom - a_top, b_bottom - b_top)

        rows: List[List[Dict[str, Any]]] = []
        for b in sorted(row, key=lambda item: item['_ymin']):
            home = next((r for r in rows if not any(stacked(b, other) for other in r)), None)
            if home is None:
                rows.append([b])
            else:
                home.append(b)
        if len(rows) < 3:
            return [row]  # two stacked pieces are often one wrapped note ("after / meals"), not a list
        for r in rows:
            r.sort(key=lambda item: item['_xmin'])
        return rows

    def rebuild_order(self, blocks: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], str]:
        if not blocks:
            return [], ""

        processed = []
        for b in blocks:
            xmin, ymin, xmax, ymax = b['bbox']
            # Slanted handwritten lines carry their true vertical band; their axis-aligned boxes overlap
            # neighbouring lines and would merge them into one reading row.
            if '_line_band' in b:
                ymin, ymax = b['_line_band']
            h = max(1, ymax - ymin)
            cy = (ymin + ymax) / 2.0
            processed.append({**b, '_h': h, '_cy': cy, '_ymin': ymin, '_xmin': xmin, '_ymax': ymax, '_xmax': xmax})

        processed.sort(key=lambda item: item['_ymin'])

        lines = []
        for block in processed:
            placed = False
            for line in lines:
                # Compare with the row's median band, not the union of its members: one tall block would
                # otherwise stretch the row and chain the next line into it.
                line_ymin = float(np.median([b['_ymin'] for b in line]))
                line_ymax = float(np.median([b['_ymax'] for b in line]))
                line_h = max(1, line_ymax - line_ymin)
                
                overlap = max(0, min(block['_ymax'], line_ymax) - max(block['_ymin'], line_ymin))
                min_h = min(block['_h'], line_h)
                
                if (overlap / float(min_h)) >= self.vertical_overlap_ratio:
                    line.append(block)
                    placed = True
                    break
            if not placed:
                lines.append([block])

        lines.sort(key=lambda line: min(b['_ymin'] for b in line))
        for line in lines:
            line.sort(key=lambda b: b['_xmin'])
        lines = [row for line in lines for part in self._split_separate_blocks(line) for row in self._unstack(part)]

        sorted_blocks = []
        text_lines = []
        idx = 1
        for line_num, line in enumerate(lines, 1):
            line_texts = []
            for b in line:
                clean_b = {k: v for k, v in b.items() if not k.startswith('_')}
                clean_b['id'] = f"block_{idx}"
                clean_b['reading_order'] = idx
                clean_b['line_number'] = line_num
                sorted_blocks.append(clean_b)
                idx += 1
                if b.get('text'):
                    line_texts.append(b['text'].strip())
            if line_texts:
                text_lines.append("  ".join(line_texts))

        raw_text = "\n".join(text_lines)
        return sorted_blocks, raw_text


def _bbox_iou(a: List[int], b: List[int]) -> float:
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


class MedIntelOCREngine:
    """
    True Hybrid Medical OCR Engine:
    - RapidOCR (ONNX) for detection & printed text recognition
    - TrOCR (VisionEncoderDecoder) for handwritten clinical text recognition
    - MedicalVocabularyPostProcessor for medicine & dosage normalization
    - ReadingOrderRebuilder for 2D layout reading-order recovery
    """
    def __init__(self, use_gpu: Optional[bool] = None):
        # None = auto: use CUDA when available (TrOCR-large is ~10x faster on a GPU). OCR_USE_GPU=0/1 forces it.
        if use_gpu is None:
            env = os.getenv("OCR_USE_GPU", "auto").strip().lower()
            if env in ("0", "false", "no"):
                use_gpu = False
            elif env in ("1", "true", "yes"):
                use_gpu = True
            else:
                try:
                    import torch
                    use_gpu = bool(torch.cuda.is_available())
                except Exception:
                    use_gpu = False
        self.use_gpu = use_gpu
        self.classifier = RegionClassifier()
        self.rebuilder = ReadingOrderRebuilder()
        self.postprocessor = MedicalVocabularyPostProcessor()
        self._rapid_ocr = None
        self._trocr_processor = None
        self._trocr_model = None
        self._htr = None
        self._model_dir = None
        self._spell = None
        self._structurer = None
        self._reviewer = None
        self._vlm = None
        self._ai_reviewer = None
        self._shared_reader = None
        self.ai_corrected = 0
        self._field_ranker = None
        self._gpu_pass = threading.Lock()  # one AI review at a time on the GPU
        self._vlm_cfg = None
        self._paddle_ocr = None
        self._init_models()

    @staticmethod
    def _find_finetuned_model_path(project_root: Path, configured_path: Optional[str] = None) -> Optional[Path]:
        """Resolve configured or training-script checkpoint locations, without guessing weights."""
        candidates = [Path(configured_path).expanduser()] if configured_path else []
        candidates.extend([
            project_root / "app" / "ai" / "models" / "trocr_medical_finetuned",
            project_root / "backend" / "app" / "ai" / "models" / "trocr_medical_finetuned",
        ])
        return next((path.resolve() for path in candidates if path.is_dir()), None)

    def _init_models(self):
        # 1. RapidOCR for printed text and fast text line detection
        try:
            from app.ai.ocr.rapid_adapter import create_rapid_ocr
            self._rapid_ocr = create_rapid_ocr(logger=logger)
            logger.info('RapidOCR (ONNX) initialized successfully')
        except Exception as e:
            logger.warning(f'RapidOCR not loaded: {e}')

        # 2. TrOCR for handwritten clinical text
        try:
            from transformers import TrOCRProcessor, VisionEncoderDecoderModel
            from app.ai.ocr.htr_engine import MedicalHTREngine, load_vocabularies
            model_id = os.getenv("TROCR_MODEL_NAME", "microsoft/trocr-base-handwritten")
            configured_path = os.getenv("TROCR_FINETUNED_MODEL_PATH")
            if configured_path and not Path(configured_path).expanduser().is_dir():
                logger.warning(f"TROCR_FINETUNED_MODEL_PATH does not exist or is not a directory: {configured_path}")
            project_root = Path(__file__).resolve().parents[4]
            finetuned_path = self._find_finetuned_model_path(project_root, configured_path)
            
            vocab_dir = None  # medical lexicon / tuned decoding only apply to the fine-tuned checkpoint
            if finetuned_path is not None:
                logger.info(f"Loading fine-tuned medical TrOCR model from {finetuned_path}")
                try:
                    self._trocr_processor = TrOCRProcessor.from_pretrained(str(finetuned_path))
                    self._trocr_model = VisionEncoderDecoderModel.from_pretrained(str(finetuned_path))
                    vocab_dir = str(finetuned_path)
                    self._model_dir = vocab_dir
                    from app.ai.ocr.htr_ensemble import configure_from
                    if configure_from(finetuned_path, device="cuda" if self.use_gpu else "cpu"):
                        logger.info("Loaded recogniser-ensemble rule fitted for this checkpoint")
                except Exception as ex:
                    logger.warning(f"Could not load fine-tuned TrOCR from {finetuned_path} ({ex}); using base model")
                    self._trocr_processor = None
                    self._trocr_model = None
            if self._trocr_model is None:
                try:
                    logger.info(f"Loading base TrOCR model: {model_id}")
                    self._trocr_processor = TrOCRProcessor.from_pretrained(model_id)
                    self._trocr_model = VisionEncoderDecoderModel.from_pretrained(model_id)
                except Exception as ex:
                    fallback_id = "microsoft/trocr-small-handwritten"
                    logger.warning(f"Could not load {model_id} ({ex}), falling back to {fallback_id}")
                    self._trocr_processor = TrOCRProcessor.from_pretrained(fallback_id)
                    self._trocr_model = VisionEncoderDecoderModel.from_pretrained(fallback_id)
            self._trocr_model.eval()
            logger.info("TrOCR model initialized successfully for handwriting recognition")
            try:
                self._htr = MedicalHTREngine(
                    self._trocr_processor,
                    self._trocr_model,
                    device="cuda" if self.use_gpu else "cpu",
                    **load_vocabularies(vocab_dir)
                )
                logger.info(f"Medical HTR engine ready (lexicon terms: {len(self._htr.corrector or [])})")
            except Exception as ex:
                logger.warning(f"Medical HTR engine unavailable, using legacy TrOCR decoding: {ex}")
        except Exception as e:
            logger.warning(f"TrOCR not loaded: {e}")

        # 3. PaddleOCR optional secondary
        try:
            from paddleocr import PaddleOCR
            self._paddle_ocr = PaddleOCR(use_angle_cls=True, lang='en', show_log=False, use_gpu=self.use_gpu)
            logger.info('PaddleOCR initialized successfully')
        except Exception:
            pass

    @staticmethod
    def _is_hallucination(text: str, crop_w: int = 0) -> bool:
        """
        Document-agnostic detector for autoregressive language model hallucinations:
        - Wikipedia / internet boilerplate strings
        - Alphabet sequence loops (e.g., 'a b c d e f g h')
        - Cyclical repeating n-grams
        - Character count disproportionate to bounding box width
        """
        if not text:
            return False
        lower = text.lower().strip()

        # 1. Blacklisted corpus boilerplate
        blacklist = [
            "what links here", "related changes", "upload file", "special pages",
            "permanent link", "page information", "cite this page", "wikidata item",
            "wikipedia", "wikimedia", "in the united states in the united states",
            "of the united states of the united", "the first time of the first time",
            "management anniversary", "cosmopolitanism formal holidays"
        ]
        for phrase in blacklist:
            if phrase in lower:
                return True

        # 2. Alphabet sequence loops (e.g. 'a b c d e f g h')
        if re.search(r'(?:[a-z]\s+){4,}[a-z]', lower):
            return True

        # 3. Repeating 2-gram to 4-gram phrase loops
        words = lower.split()
        if len(words) >= 6:
            for n in range(2, 5):
                for i in range(len(words) - 2 * n + 1):
                    if words[i:i+n] == words[i+n:i+2*n]:
                        return True

        # 4. Extreme length disparity (e.g. 50px box generating 100 characters)
        if crop_w > 0 and len(text) > (crop_w / 4.5) + 12:
            return True

        return False

    def _trocr_recognize(self, crop: np.ndarray) -> Tuple[str, float]:
        """
        Runs TrOCR on a cropped handwritten line image with anti-hallucination guardrails.
        Returns recognized string and model confidence score.
        """
        if self._trocr_processor is None or self._trocr_model is None or crop is None or crop.size == 0:
            return "", 0.0
        if self._htr is not None:
            try:
                return self._htr.recognize(crop)
            except Exception as e:
                logger.warning(f"Medical HTR engine failed, falling back to legacy TrOCR decoding: {e}")
        try:
            import torch
            import torch.nn.functional as F
            from PIL import Image

            # Ensure proper RGB channels
            if len(crop.shape) == 2:
                rgb = cv2.cvtColor(crop, cv2.COLOR_GRAY2RGB)
            elif len(crop.shape) == 3 and crop.shape[2] == 3:
                rgb = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
            else:
                rgb = crop

            # Ensure minimum height for ViT patch embedding
            h, w = rgb.shape[:2]
            if h < 24:
                scale = 24.0 / float(h)
                rgb = cv2.resize(rgb, (int(w * scale), 24), interpolation=cv2.INTER_CUBIC)

            pil_img = Image.fromarray(rgb)
            pixel_values = self._trocr_processor(pil_img, return_tensors='pt').pixel_values.to(self._trocr_model.device)

            # Width-proportional max token constraint prevents runaway generation
            max_tokens = min(32, max(8, int(w / 7)))

            with torch.no_grad():
                generated_outputs = self._trocr_model.generate(
                    pixel_values,
                    max_new_tokens=max_tokens,
                    repetition_penalty=2.0,
                    no_repeat_ngram_size=3,
                    early_stopping=True,
                    return_dict_in_generate=True,
                    output_scores=True
                )

            token_ids = generated_outputs.sequences
            raw_text = self._trocr_processor.batch_decode(token_ids, skip_special_tokens=True)[0].strip()

            if hasattr(generated_outputs, 'scores') and generated_outputs.scores:
                probs = [float(F.softmax(score, dim=-1).max().item()) for score in generated_outputs.scores]
                conf = float(np.mean(probs)) if probs else 0.85
            else:
                conf = 0.88

            return raw_text, round(conf, 4)
        except Exception as e:
            logger.error(f"TrOCR recognition error: {e}")
            return "", 0.0

    def detect_regions(self, image: np.ndarray) -> List[Dict[str, Any]]:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if len(image.shape) == 3 else image.copy()
        kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (25, 5))
        grad = cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)))
        _, thresh = cv2.threshold(grad, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        dilated = cv2.dilate(thresh, kernel, iterations=2)
        contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        h_img, w_img = gray.shape[:2]
        
        regions = []
        for cnt in contours:
            x, y, w, h = cv2.boundingRect(cnt)
            if w > 15 and h > 8 and w < w_img * 0.99 and h < h_img * 0.98:
                regions.append({
                    'bbox': [x, y, x + w, y + h],
                    'crop': image[y:y+h, x:x+w]
                })
        return regions

    def _recognize_line_group(self, group: List[Dict[str, Any]], image: np.ndarray) -> Optional[Dict[str, Any]]:
        """
        Takes a group of horizontally adjacent detection items on the same baseline,
        crops the entire consolidated line from the high-res image, and runs line-level recognition.
        """
        if not group:
            return None
        h_img, w_img = image.shape[:2]

        xmin = max(0, min(it['bbox'][0] for it in group))
        ymin = max(0, min(it['bbox'][1] for it in group))
        xmax = min(w_img, max(it['bbox'][2] for it in group))
        ymax = min(h_img, max(it['bbox'][3] for it in group))

        # Add 2px margin to ensure full ascenders/descenders are captured
        c_ymin = max(0, ymin - 2)
        c_ymax = min(h_img, ymax + 2)
        c_xmin = max(0, xmin - 2)
        c_xmax = min(w_img, xmax + 2)

        line_crop = image[c_ymin:c_ymax, c_xmin:c_xmax]
        crop_w = c_xmax - c_xmin

        joined_text = " ".join(it['text'].strip() for it in group if it.get('text')).strip()
        avg_conf = float(np.mean([it['confidence'] for it in group]))

        # Pure morphological classification: variance of stroke and baseline drift
        region_type = self.classifier.classify(line_crop, base_score=avg_conf, rapid_text=joined_text)

        final_text = joined_text
        final_conf = avg_conf
        model_used = 'rapidocr-printed'

        if region_type == 'handwritten' and self._trocr_model is not None:
            trocr_text, trocr_conf = self._trocr_recognize(line_crop)
            if trocr_text and not self._is_hallucination(trocr_text, crop_w=crop_w):
                final_text = trocr_text
                final_conf = trocr_conf
                model_used = 'trocr-handwritten'
            else:
                model_used = 'rapidocr-fallback'
                region_type = 'printed'
        else:
            # Printed line recognition on the complete line crop with small/low-res enhancement
            enhanced_crop, _ = enhance_small_or_lowres_text(line_crop, target_min_height=36)
            if self._rapid_ocr is not None and hasattr(self._rapid_ocr, 'text_recognizer') and enhanced_crop.size > 0:
                try:
                    rec_res, _ = self._rapid_ocr.text_recognizer([enhanced_crop])
                    if rec_res and rec_res[0][0]:
                        rec_line_text = rec_res[0][0].strip()
                        rec_score = float(rec_res[0][1])
                        if len(group) > 1:
                            if rec_score > 0.70 and abs(len(rec_line_text) - len(joined_text)) <= max(4, int(len(joined_text) * 0.45)):
                                final_text = rec_line_text
                                final_conf = rec_score
                        else:
                            if rec_score > avg_conf:
                                final_text = rec_line_text
                                final_conf = rec_score
                except Exception:
                    pass

        final_text = self.postprocessor.clean_text(final_text)
        if not final_text:
            return None

        bw = max(1, xmax - xmin)
        bh = max(1, ymax - ymin)
        norm_bbox = [
            round(float(xmin) / max(1, w_img), 5),
            round(float(ymin) / max(1, h_img), 5),
            round(float(xmax) / max(1, w_img), 5),
            round(float(ymax) / max(1, h_img), 5)
        ]

        return {
            'text': final_text,
            'confidence': round(final_conf, 4),
            'source': region_type,
            'model_used': model_used,
            'bbox': [xmin, ymin, xmax, ymax],
            'normalized_bbox': norm_bbox,
            'width': bw,
            'height': bh,
            'status': self._get_status(final_conf)
        }

    def group_and_merge_lines(self, items: List[Dict[str, Any]], image: np.ndarray) -> List[Dict[str, Any]]:
        """
        Consolidates detection fragments into complete text-line candidates using spatial
        baseline overlap and horizontal proximity, then runs complete line recognition.
        """
        if not items:
            return []

        # 1. Filter micro-noise fragments
        valid_items = []
        for it in items:
            w = it['bbox'][2] - it['bbox'][0]
            h = it['bbox'][3] - it['bbox'][1]
            conf = it['confidence']
            text = it.get('text', '')
            if w < 6 or h < 6:
                continue
            if conf < 0.40 and len(text) <= 2:
                continue
            valid_items.append(it)

        if not valid_items:
            valid_items = items

        # 2. Sort primarily by ymin, secondarily by xmin
        sorted_items = sorted(valid_items, key=lambda b: (b['bbox'][1], b['bbox'][0]))

        # 3. Cluster into lines based on baseline overlap
        lines = []
        for item in sorted_items:
            b_ymin, b_ymax = item['bbox'][1], item['bbox'][3]
            b_h = max(1, b_ymax - b_ymin)
            b_mid = (b_ymin + b_ymax) / 2.0

            placed = False
            for line in lines:
                line_ymin = min(it['bbox'][1] for it in line)
                line_ymax = max(it['bbox'][3] for it in line)
                line_h = max(1, line_ymax - line_ymin)
                line_mid = (line_ymin + line_ymax) / 2.0

                overlap = max(0, min(b_ymax, line_ymax) - max(b_ymin, line_ymin))
                overlap_ratio = overlap / min(b_h, line_h)
                mid_diff = abs(b_mid - line_mid)

                if overlap_ratio >= 0.45 or mid_diff <= 0.4 * min(b_h, line_h):
                    line.append(item)
                    placed = True
                    break
            if not placed:
                lines.append([item])

        # 4. Within each line, merge adjacent boxes into complete line crops
        consolidated_blocks = []
        for line in lines:
            line.sort(key=lambda it: it['bbox'][0])

            cur_group = []
            for item in line:
                if not cur_group:
                    cur_group = [item]
                else:
                    prev_x2 = max(it['bbox'][2] for it in cur_group)
                    cur_x1 = item['bbox'][0]
                    line_h = max(max(it['bbox'][3] - it['bbox'][1] for it in cur_group), item['bbox'][3] - item['bbox'][1])
                    gap = cur_x1 - prev_x2

                    if -0.3 * line_h <= gap <= 2.2 * line_h:
                        cur_group.append(item)
                    else:
                        block = self._recognize_line_group(cur_group, image)
                        if block:
                            consolidated_blocks.append(block)
                        cur_group = [item]
            if cur_group:
                block = self._recognize_line_group(cur_group, image)
                if block:
                    consolidated_blocks.append(block)

        consolidated_blocks.sort(key=lambda b: (b['bbox'][1], b['bbox'][0]))
        return consolidated_blocks

    def _detect_items(self, image: np.ndarray, input_mode: str) -> List[Dict[str, Any]]:
        """Text detection: RapidOCR (with quads) and a morphological contour fallback."""
        h_img, w_img = image.shape[:2]
        raw_items = []

        # 1. Primary: RapidOCR Detection
        if self._rapid_ocr is not None:
            try:
                if input_mode in ('screen', 'digital'):
                    det_kwargs = {'box_thresh': 0.42, 'unclip_ratio': 1.85, 'text_score': 0.38}
                else:
                    det_kwargs = {'box_thresh': 0.45, 'unclip_ratio': 1.75, 'text_score': 0.40}
                ocr_results, elapse = self._rapid_ocr(image, **det_kwargs)
                if ocr_results:
                    for idx, item in enumerate(ocr_results):
                        box, rapid_text, rapid_score = item[0], item[1], float(item[2])
                        xs = [int(p[0]) for p in box]
                        ys = [int(p[1]) for p in box]
                        xmin, xmax = max(0, min(xs)), min(w_img, max(xs))
                        ymin, ymax = max(0, min(ys)), min(h_img, max(ys))

                        rapid_text_clean = rapid_text.replace('\u53e3', '[ ]').replace('\u25a1', '[ ]')
                        raw_items.append({
                            'id': f'raw_{idx + 1}',
                            'text': rapid_text_clean,
                            'confidence': round(rapid_score, 4),
                            'bbox': [xmin, ymin, xmax, ymax],
                            'quad': box
                        })
            except Exception as e:
                logger.error(f'RapidOCR execution failed: {e}')

        # 2. Secondary: Contour Detection Fallback
        if not raw_items:
            detected_regions = self.detect_regions(image)
            for idx, r in enumerate(detected_regions):
                xmin, ymin, xmax, ymax = r['bbox']
                raw_items.append({
                    'id': f'raw_{idx + 1}',
                    'text': '',
                    'confidence': 0.70,
                    'bbox': [xmin, ymin, xmax, ymax]
                })
        return raw_items

    def _vocabularies(self) -> Dict[str, Any]:
        """
        The checkpoint's vocabularies, with its drug terms extended by the bundled Indian brand list and the
        hospital formulary (OCR_FORMULARY: one name per line, or a CSV whose first column is the name).
        """
        if getattr(self, '_vocab_cache', None) is not None:
            return self._vocab_cache
        vocab: Dict[str, Any] = {}
        if self._model_dir:
            try:
                with open(os.path.join(self._model_dir, "medical_lexicon.json"), "r", encoding="utf-8") as f:
                    vocab = json.load(f)
            except Exception:
                vocab = {}
        terms = list(vocab.get("terms", []))
        known = {t.lower() for t in terms}
        sources = [os.path.join(os.path.dirname(os.path.abspath(__file__)), "drug_names_india.txt"),
                   os.getenv("OCR_FORMULARY", "")]
        for path in sources:
            if not path or not os.path.exists(path):
                continue
            try:
                with open(path, "r", encoding="utf-8-sig") as f:
                    for line in f:
                        name = line.split("#", 1)[0].split(",", 1)[0].strip().strip('"')
                        if name.lower() in ("name", "drug", "brand", "drug name", "brand name", "item", "item name"):
                            continue  # a CSV header
                        if len(name) >= 2 and name.lower() not in known:
                            terms.append(name)
                            known.add(name.lower())
            except Exception as e:
                logger.warning(f"Drug list {path} unreadable: {e}")
        if terms:
            vocab["terms"] = terms
        self._vocab_cache = vocab
        return vocab

    def _spell_corrector(self):
        """Context spelling correction for handwritten lines (HTR_SPELL_CORRECTION=0 disables it)."""
        if self._spell is None:
            self._spell = False
            if os.getenv("HTR_SPELL_CORRECTION", "1") != "0" and self._model_dir:
                try:
                    from app.ai.ocr.htr_language_model import ContextSpellCorrector
                    params = {}
                    cfg_path = os.path.join(self._model_dir, "spell_correction.json")
                    if os.path.exists(cfg_path):
                        with open(cfg_path, "r", encoding="utf-8") as f:
                            params = json.load(f).get("params", {})
                    vocab = self._vocabularies()
                    self._spell = ContextSpellCorrector(
                        extra_words=vocab.get("common_words", []), protected_terms=vocab.get("terms", []),
                        device="cuda" if self.use_gpu else "cpu", params=params,
                    )
                except Exception as e:
                    logger.warning(f"Spelling correction unavailable: {e}")
        return self._spell or None

    def _vlm_reader(self):
        """
        Optional local vision-language reader for flagged lines: HTR_VLM=1, a GPU, and a rule fitted for this
        checkpoint (<checkpoint>/vlm.json, scripts/fit_vlm_rule.py) are all required.
        """
        if self._vlm is None:
            self._vlm = False
            cfg_path = os.path.join(self._model_dir or "", "vlm.json")
            if os.getenv("HTR_VLM", "0") == "1" and self.use_gpu and os.path.exists(cfg_path):
                try:
                    with open(cfg_path, "r", encoding="utf-8") as f:
                        self._vlm_cfg = json.load(f)
                    from app.ai.ocr.vlm_reader import VLMLineReader
                    self._vlm = VLMLineReader(model=self._vlm_cfg.get("model"), device="cuda")
                    logger.info(f"VLM line reader enabled ({self._vlm.model_id})")
                except Exception as e:
                    logger.warning(f"VLM line reader unavailable: {e}")
                    self._vlm = False
        return self._vlm or None

    def page_rotation(self, image: np.ndarray) -> int:
        """Clockwise turn (0/90/180/270) that makes a page upright, read from its text (OCR_AUTO_ORIENT=0 disables)."""
        if self._rapid_ocr is None or os.getenv("OCR_AUTO_ORIENT", "1") == "0":
            return 0
        try:
            from app.ai.ocr.page_orientation import detect_rotation
            return detect_rotation(image, self._rapid_ocr)
        except Exception as e:
            logger.warning(f'Page orientation check failed: {e}')
            return 0

    def extract_structured(self, blocks: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Medications, patient fields, lab results and key-values with provenance; never edits OCR text."""
        try:
            if self._structurer is None:
                from app.ai.ocr.medical_structurer import MedicalStructurer
                vocab = self._vocabularies()
                self._structurer = MedicalStructurer(vocab.get("terms", []), vocab.get("common_words", []))
            return self._structurer.extract(blocks)
        except Exception as e:
            logger.warning(f"Structured extraction failed: {e}")
            return None

    def _image_scorer(self, crop: Optional[np.ndarray]):
        """Scores candidate lines against a line crop with the handwriting recogniser (None without one)."""
        if self._htr is None or crop is None or crop.size == 0:
            return None
        encoded = []  # the crop is encoded on first use, then shared by every suspicious word on the line

        def score(texts):
            if not encoded:
                encoded.append(self._htr.encode_crop(crop))
            return self._htr.score_texts(None, texts, encoded=encoded[0])
        return score

    def _spell_correct_blocks(self, blocks: List[Dict[str, Any]], image: Optional[np.ndarray] = None) -> None:
        spell = self._spell_corrector()
        if spell is None:
            return
        for b in blocks:
            if not b.get('text') or b.get('corrections'):
                continue
            crop = None
            if image is not None and b.get('bbox'):
                x0, y0, x1, y1 = (int(round(v)) for v in b['bbox'][:4])
                crop = image[max(0, y0):max(0, y1), max(0, x0):max(0, x1)]
            try:
                text, corrections = spell.correct_line(b['text'], image_score=self._image_scorer(crop))
            except Exception as e:
                logger.warning(f"Spelling correction failed on a line: {e}")
                continue
            if corrections:
                b.update(raw_text=b['text'], text=text, corrections=corrections,
                         text_provenance=f"{b.get('text_provenance', 'rapid')}+lm")

    def _restore_wrapped_words(self, blocks: List[Dict[str, Any]]) -> None:
        """
        Undo an auto-correction of a line's last word when it is the first half of a word broken across lines
        ("recommenda" / "tion" is not "recommend"); the formatter rejoins the halves. Needs every line's final text.
        """
        spell = self._spell_corrector()
        if spell is None:
            return
        ordered = [b for b in sorted(blocks, key=lambda b: (b.get('page', 1), b.get('reading_order', 0)))
                   if (b.get('text') or '').strip() and b.get('role') != 'margin_note']
        for b, nxt in zip(ordered, ordered[1:]):
            fixes = b.get('corrections') or []
            words, head = b['text'].split(), nxt['text'].split()[0].rstrip('.,;:')
            if not fixes or fixes[-1].get('to') != words[-1] or not head.isalpha() or not head[:1].islower():
                continue
            original = fixes[-1].get('from', '')
            if original.isalpha() and len(head) >= 2 and spell._is_known(original + head):
                b['text'] = b['text'][:b['text'].rfind(words[-1])] + original
                b['corrections'] = fixes[:-1]

    def review_blocks(self, blocks: List[Dict[str, Any]]) -> Dict[str, int]:
        """Flags words to check (recogniser disagreement, unknown spelling, auto-corrections) with suggestions."""
        self._restore_wrapped_words(blocks)
        try:
            if self._reviewer is None:
                from app.ai.ocr.text_review import TextReviewer
                vocab = self._vocabularies()
                self._reviewer = TextReviewer(vocab.get("common_words", []), vocab.get("terms", []),
                                              spell=self._spell_corrector())
            return self._reviewer.review(blocks)
        except Exception as e:
            logger.warning(f"Text review failed: {e}")
            return {"flagged_words": 0, "lines_to_check": 0}

    def _ai_word_reviewer(self):
        """
        Local AI word suggestions (HTR_AI_SUGGESTIONS=1, GPU only). They are flags; with HTR_AI_CORRECT=1 jumbled
        words are corrected in the text and flagged "is this correct?". Never triggers a model download.
        """
        if self._ai_reviewer is None:
            self._ai_reviewer = False
            if os.getenv("HTR_AI_SUGGESTIONS", "0") == "1" and self.use_gpu:
                from app.ai.ocr.vlm_reader import cached_model
                if not os.getenv("HTR_VLM_MODEL") and cached_model() is None:
                    logger.info("AI word suggestions skipped: no local Qwen3-VL model downloaded")
                    return None
                try:
                    from app.ai.ocr.ai_word_review import AIWordReviewer
                    vocab = self._vocabularies()
                    known = self._reviewer._is_known if self._reviewer else (lambda _w: False)
                    def ink(crop, texts):
                        return self._htr.score_texts(crop, texts)
                    reader = self._local_vlm()
                    if reader is None:
                        raise RuntimeError("no local vision-language model")
                    self._ai_reviewer = AIWordReviewer(reader, known, vocab.get("terms", []),
                                                       ink_score=ink if self._htr is not None else None,
                                                       correct=os.getenv("HTR_AI_CORRECT", "0") == "1")
                    logger.info(f"AI word suggestions enabled ({self._ai_reviewer.reader.model_id})")
                except Exception as e:
                    logger.warning(f"AI word suggestions unavailable: {e}")
                    self._ai_reviewer = False
        return self._ai_reviewer or None

    def _local_vlm(self):
        """
        One local vision-language model for AI word suggestions and the field check, loaded once: the largest
        Qwen3-VL already downloaded (HTR_VLM_MODEL overrides), 4-bit on the GPU when it is over 3B.
        """
        if self._shared_reader is None:
            self._shared_reader = False
            if self.use_gpu:
                try:
                    from app.ai.ocr.vlm_reader import VLMLineReader
                    self._shared_reader = VLMLineReader(device="cuda")
                    logger.info(f"Local vision-language model loaded ({self._shared_reader.model_id}, "
                                f"{self._shared_reader.quantization})")
                except Exception as e:
                    logger.warning(f"Local vision-language model unavailable: {e}")
        return self._shared_reader or None

    def _field_checker(self):
        """
        Local AI check of critical fields (HTR_FIELD_CHECK=1, GPU only): ranks candidates, never edits values.
        Never triggers a download: without HTR_VLM_MODEL it runs only if a Qwen3-VL model is already cached.
        """
        if self._field_ranker is None:
            self._field_ranker = False
            if os.getenv("HTR_FIELD_CHECK", "0") == "1" and self.use_gpu:
                from app.ai.ocr.vlm_reader import cached_model
                if not os.getenv("HTR_VLM_MODEL") and cached_model() is None:
                    logger.info("AI field check skipped: no local Qwen3-VL model downloaded")
                    return None
                reader = self._local_vlm()
                if reader is not None:
                    from app.ai.ocr.field_ranker import FieldRanker
                    params = {}
                    cfg_path = os.path.join(self._model_dir or "", "field_check.json")
                    if os.path.exists(cfg_path):
                        with open(cfg_path, "r", encoding="utf-8") as f:
                            params = json.load(f).get("params", {})
                    self._field_ranker = FieldRanker(reader, params,
                                                     correct=os.getenv("HTR_AI_CORRECT", "0") == "1")
                    logger.info(f"AI field check enabled ({reader.model_id})")
        return self._field_ranker or None

    def check_fields(self, fields: List[Dict[str, Any]], page_images: Dict[int, np.ndarray]) -> Optional[Dict[str, int]]:
        """Runs the local AI field check on critical fields; returns counts by verdict (None when disabled)."""
        ranker = self._field_checker()
        if ranker is None or not fields:
            return None
        from app.ai.ocr.field_ranker import line_crop

        def crop_for(f):
            return line_crop(page_images.get(f.get('source_page') or 1), f.get('source_bbox'))
        try:
            with self._gpu_pass:
                return ranker.check(fields, crop_for)
        except Exception as e:
            logger.warning(f"AI field check failed: {e}")
            return None

    def suggest_words(self, blocks: List[Dict[str, Any]], page_images: Dict[int, np.ndarray]) -> int:
        """
        Adds local AI word proposals to `block.review`; returns how many (0 when disabled). With HTR_AI_CORRECT=1
        jumbled words are corrected in the text and flagged; `self.ai_corrected` says how many.
        """
        self.ai_corrected = 0
        reviewer = self._ai_word_reviewer()
        if reviewer is None:
            return 0
        def crop_for(b):
            image = page_images.get(b.get('page', 1))
            if image is None:
                return None
            x0, y0, x1, y1 = (int(round(v)) for v in b['bbox'][:4])
            pad = int(0.12 * max(1, y1 - y0))
            h, w = image.shape[:2]
            return image[max(0, y0 - pad):min(h, y1 + pad), max(0, x0 - pad):min(w, x1 + pad)]
        try:
            with self._gpu_pass:
                made = reviewer.review(blocks, crop_for)
            self.ai_corrected = reviewer.corrected
            return made
        except Exception as e:
            logger.warning(f"AI word suggestions failed: {e}")
            return 0

    def format_document(self, blocks: List[Dict[str, Any]], structured: Optional[Dict[str, Any]]) -> Optional[str]:
        """Formatted reading (sections, numbered medicines, paragraphs); raw_text keeps the as-read order."""
        try:
            from app.ai.ocr.document_formatter import format_document
            is_word = self._reviewer._is_known if self._reviewer else None
            return format_document(blocks, structured, is_word=is_word)
        except Exception as e:
            logger.warning(f"Document formatting failed: {e}")
            return None

    def format_sections(self, blocks: List[Dict[str, Any]], structured: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """A clinical page as the template's sections (OCR_FORMAT_TEMPLATE), for an HIS form; None otherwise."""
        try:
            from app.ai.ocr.document_formatter import format_sections
            return format_sections(blocks, structured)
        except Exception as e:
            logger.warning(f"Section formatting failed: {e}")
            return None

    def _partition_handwriting(
        self,
        items: List[Dict[str, Any]],
        image: np.ndarray,
        input_mode: str,
        ink_image: Optional[np.ndarray] = None
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], bool]:
        """
        Splits detections into a confident printed path (PP-OCR score >= PRINTED_CONF_THRESHOLD) and an
        uncertain path that gets the handwriting layout + recogniser ensemble. Detections whose ink is far fainter than the page's writing and that
        the recogniser is unsure about are dropped as bleed-through from the reverse side of the sheet.
        """
        if (self._trocr_model is None or input_mode in ('screen', 'digital')
                or not items or any('quad' not in it for it in items)):
            return items, [], False
        from app.ai.ocr.htr_layout import _ink_level, order_quad

        if len(items) >= 3:
            # Ink darkness is judged on the original pixels: contrast enhancement lightens or darkens strokes
            # unevenly and would make real writing look like show-through
            ink_src = ink_image if ink_image is not None and ink_image.shape[:2] == image.shape[:2] else image
            inks = [_ink_level(ink_src, order_quad(it['quad'])) for it in items]
            page_ink = float(np.median(inks))
            items = [it for it, ink in zip(items, inks) if not (ink > page_ink + 45 and it['confidence'] < 0.9)]
        from app.ai.ocr.htr_ensemble import PRINTED_CONF_THRESHOLD
        printed = [it for it in items if it['confidence'] >= PRINTED_CONF_THRESHOLD]
        uncertain = [it for it in items if it['confidence'] < PRINTED_CONF_THRESHOLD]
        # "Handwritten page" (read from original pixels, missed-line recovery) needs genuinely unsure
        # readings; print scoring just under the routing threshold must not trip it.
        unsure = [it for it in items if it['confidence'] < 0.85]
        page_handwritten = len(items) >= 3 and len(unsure) >= 0.5 * len(items)
        return printed, uncertain, page_handwritten

    def _recognize_handwritten_lines(
        self,
        items: List[Dict[str, Any]],
        image: np.ndarray,
        page_handwritten: bool,
        mask_items: Optional[List[Dict[str, Any]]] = None,
        recovery_image: Optional[np.ndarray] = None
    ) -> List[Dict[str, Any]]:
        """
        Handwriting layout path: rectified + merged + split + recovered line crops, then a recogniser
        ensemble per line (PP-OCR vs medical TrOCR, long lines recognised in chunks by TrOCR) keeping the
        reading that is more confident and made of real words.
        """
        from app.ai.ocr.htr_ensemble import choose
        from app.ai.ocr.htr_layout import HandwritingLineBuilder, quad_geometry, split_long_line, straighten_line

        h_img, w_img = image.shape[:2]
        builder = HandwritingLineBuilder(detector=self._rapid_ocr)
        lines = builder.build(image, [it['quad'] for it in items],
                              mask_quads=[it['quad'] for it in (mask_items or []) if 'quad' in it],
                              recovery_image=recovery_image)
        if not lines:
            return []

        def read_trocr(crops: List[np.ndarray]) -> List[Tuple[str, float]]:
            """TrOCR reading per crop (chunked for out-of-distribution wide strips)."""
            chunks, owner = [], []
            for li, crop in enumerate(crops):
                for part in split_long_line(crop):
                    chunks.append(part)
                    owner.append(li)
            if self._htr is not None:
                try:
                    results = self._htr.recognize_batch(chunks)
                    recognized = [(r['text'], r['confidence']) for r in results]
                except Exception as e:
                    logger.warning(f"Batched HTR failed, recognising chunks one by one: {e}")
                    recognized = [self._trocr_recognize(c) for c in chunks]
            else:
                recognized = [self._trocr_recognize(c) for c in chunks]
            readings = []
            for li, crop in enumerate(crops):
                parts = [(recognized[k], chunks[k].shape[1]) for k in range(len(chunks)) if owner[k] == li]
                text = " ".join(t for (t, _), _ in parts if t).strip()
                conf = sum(c * w for (_, c), w in parts) / (sum(w for _, w in parts) or 1)
                if text and self._is_hallucination(text, crop_w=crop.shape[1]):
                    text, conf = "", 0.0
                readings.append((text, conf))
            return readings

        def read_rapid(crops: List[np.ndarray]) -> List[Tuple[str, float]]:
            """PP-OCR reading per crop; small crops are upscaled exactly as on the printed path."""
            if not crops or self._rapid_ocr is None or not hasattr(self._rapid_ocr, 'text_recognizer'):
                return [("", 0.0)] * len(crops)
            try:
                enhanced = [enhance_small_or_lowres_text(c, target_min_height=36)[0] for c in crops]
                rec_res, _ = self._rapid_ocr.text_recognizer(enhanced)
                return [(str(t).strip(), float(c)) for t, c in rec_res]
            except Exception as e:
                logger.warning(f"RapidOCR line recognition failed: {e}")
                return [("", 0.0)] * len(crops)

        # 1. Both recognisers read each rectified line
        trocr_readings = read_trocr([ln['crop'] for ln in lines])
        rapid_readings = read_rapid([ln['crop'] for ln in lines])

        # Where neighbouring lines intrude into a crop, each recogniser also reads the line followed and straightened,
        # and keeps whichever version it is more confident in
        straightened = [(li, s) for li, s in ((li, straighten_line(ln['crop'])) for li, ln in enumerate(lines))
                        if s is not lines[li]['crop']]
        if straightened:
            crops = [s for _, s in straightened]
            for (li, crop), trocr_alt, rapid_alt in zip(straightened, read_trocr(crops), read_rapid(crops)):
                # Short strips are often signatures, where a confident reading would hide the scribble
                if len(trocr_alt[0].split()) >= 3 and trocr_alt[1] > trocr_readings[li][1] + STRAIGHTENED_MARGIN:
                    trocr_readings[li] = trocr_alt
                    lines[li]['crop'] = crop
                if len(rapid_alt[0].split()) >= 3 and rapid_alt[1] > rapid_readings[li][1] + STRAIGHTENED_MARGIN:
                    rapid_readings[li] = rapid_alt

        # A line that is exactly one first-pass detection also keeps the detector's own reading
        for li, ln in enumerate(lines):
            if ln['members'] != 1 or ln.get('recovered'):
                continue
            match = max(items, key=lambda it: _bbox_iou(it['bbox'], ln['bbox']))
            if _bbox_iou(match['bbox'], ln['bbox']) >= 0.6 and match.get('text', '').strip() \
                    and match['confidence'] > rapid_readings[li][1]:
                rapid_readings[li] = (match['text'].strip(), float(match['confidence']))
        validity = self._htr.word_validity if self._htr is not None else (lambda _t: 0.0)

        # Ensemble choice per line, then the optional VLM for lines that stay uncertain
        choices, trocr_confs = [], []
        for li, ln in enumerate(lines):
            trocr_text, trocr_conf = trocr_readings[li]
            choices.append(list(choose(rapid_readings[li], (trocr_text, trocr_conf), validity)) + [trocr_text])
            trocr_confs.append(trocr_conf)
        vlm = self._vlm_reader()
        if vlm is not None:
            cfg = self._vlm_cfg
            flagged = [li for li, c in enumerate(choices) if c[1] < cfg["gate"]]
            if flagged:
                try:
                    hints = [(rapid_readings[li][0], choices[li][3]) for li in flagged] if cfg.get("mode") == "hint" else None
                    readings = vlm.read([lines[li]['crop'] for li in flagged], hints=hints)
                    from app.ai.ocr.htr_engine import _levenshtein
                    for li, (vt, vc) in zip(flagged, readings):
                        refs = [r for r in (rapid_readings[li][0], choices[li][3]) if r]
                        anchored = any(_levenshtein(vt.lower(), r.lower()) / max(1, len(r)) <= cfg["anchor"] for r in refs)
                        if vt and vc >= cfg["min_conf"] and anchored:
                            choices[li] = [vt, vc, "vlm", choices[li][3]]
                except Exception as e:
                    logger.warning(f"VLM reading failed: {e}")

        blocks = []
        for li, ln in enumerate(lines):
            text, conf, engine = choices[li][0], choices[li][1], choices[li][2]
            # A reading no recogniser stands behind is not printed as fact
            unread = engine == 'trocr' and unsupported_reading(text, trocr_confs[li], *rapid_readings[li])
            dose, age_sex = _DOSE_ONLY.match(text or ''), _AGE_SEX_READ.match(rapid_readings[li][0] or '')
            if dose and age_sex and dose.group(1) == age_sex.group(1):
                text = f"{age_sex.group(1)}/{age_sex.group(2).upper()}"
            recognised, corrections = text, []
            spell = self._spell_corrector()
            if spell is not None and text:
                try:
                    # Where the two recognisers read a word differently and both are real words, the line's
                    # context picks one ("gun paint" / "gum paint"); then unknown words are corrected
                    other = rapid_readings[li][0] if engine != 'rapid' else choices[li][3]
                    text, corrections = spell.choose_reading(text, other or '')
                    text, fixed = spell.correct_line(text, image_score=self._image_scorer(ln.get('crop')))
                    corrections += fixed
                    if engine == 'trocr':
                        text, fused = spell.fuse_readings(text, rapid_readings[li][0])
                        corrections += fused
                except Exception as e:
                    logger.warning(f"Spelling correction failed on a line: {e}")
            if engine == 'trocr':
                model_used, source = 'trocr-handwritten', 'handwritten'
            elif engine == 'vlm':
                model_used, source = 'vlm-handwritten', 'handwritten'
            elif page_handwritten:
                model_used, source = 'rapidocr-handwritten', 'handwritten'
            else:
                model_used, source = 'rapidocr-printed', 'printed'
            text = self.postprocessor.clean_text(text)
            if not text:
                continue
            xmin, ymin, xmax, ymax = ln['bbox']
            center, _, _, line_h = quad_geometry(ln['quad'])
            if corrections:
                extra = {'raw_text': recognised, 'corrections': corrections, 'text_provenance': f"{engine}+lm"}
            else:
                extra = {'text_provenance': engine}
            # Both recognisers' readings: where they disagree, the review step offers the other reading
            extra['readings'] = {k: v for k, v in (('ppocr', rapid_readings[li][0]), ('trocr', choices[li][3])) if v}
            blocks.append({
                **extra,
                '_line_band': [float(center[1] - line_h / 2.0), float(center[1] + line_h / 2.0)],
                '_unread': unread,
                # Text right after a brace or bracket is a note on what the brace gathers, not the same line
                '_after_separator': any(
                    xmin - line_h <= (sp[0] + sp[2]) / 2.0 <= xmin + 0.5 * line_h
                    and min(ymax, sp[3]) - max(ymin, sp[1]) > 0.5 * (ymax - ymin)
                    for sp in builder.separators),
                'text': text,
                'confidence': round(float(conf), 4),
                'source': source,
                'model_used': model_used,
                'bbox': [xmin, ymin, xmax, ymax],
                'normalized_bbox': [
                    round(float(xmin) / max(1, w_img), 5),
                    round(float(ymin) / max(1, h_img), 5),
                    round(float(xmax) / max(1, w_img), 5),
                    round(float(ymax) / max(1, h_img), 5)
                ],
                'width': max(1, xmax - xmin),
                'height': max(1, ymax - ymin),
                'status': self._get_status(conf)
            })
        return blocks

    def process_document(
        self,
        image: np.ndarray,
        doc_name: str = 'document',
        page_num: int = 1,
        input_mode: str = 'auto',
        debug: bool = False,
        original_image: Optional[np.ndarray] = None
    ) -> Dict[str, Any]:
        """
        True Hybrid Processing Pipeline:
        1. High-resolution text detection.
        2. Spatial grouping into complete line candidates.
        3. Line-level crop recognition (RapidOCR / TrOCR).
        4. Medical lexicon normalization.
        5. Reading-order reconstruction.
        """
        raw_items = self._detect_items(image, input_mode)

        # 3. Spatial Line Grouping & Complete Line Crop Recognition
        #    Handwritten detections take the handwriting layout path (rectified, merged, recovered lines)
        printed_items, handwritten_items, page_handwritten = self._partition_handwriting(
            raw_items, image, input_mode, ink_image=original_image
        )
        if page_handwritten and original_image is not None and original_image is not image:
            # Handwriting is read from the original pixels: contrast boosting and smoothing tuned for print
            # amplify bleed-through and soften pen strokes. Re-detect so coordinates match those pixels.
            image = original_image if original_image.ndim == 3 else cv2.cvtColor(original_image, cv2.COLOR_GRAY2BGR)
            raw_items = self._detect_items(image, input_mode)
            printed_items, handwritten_items, page_handwritten = self._partition_handwriting(raw_items, image, input_mode)
        h_img, w_img = image.shape[:2]
        consolidated_blocks = self.group_and_merge_lines(printed_items, image) if printed_items else []
        if input_mode not in ('screen', 'digital'):
            # Lines PP-OCR read confidently get the same context spelling pass as the handwriting path (on
            # mixed pages many of them are handwriting); it only touches unknown words the LM clearly prefers fixed
            self._spell_correct_blocks(consolidated_blocks, image)
        if handwritten_items or (input_mode not in ('screen', 'digital') and self._trocr_model is not None
                                 and any('quad' in it for it in printed_items)):
            # Also runs with no uncertain detections: missed-line recovery searches the original pixels
            consolidated_blocks += self._recognize_handwritten_lines(
                handwritten_items, image, page_handwritten, mask_items=printed_items,
                recovery_image=original_image
            )

        # 4. Layout roles (margin notes and their scope, signatures, header / footer) for scanned pages
        if input_mode not in ('screen', 'digital') and consolidated_blocks:
            try:
                from app.ai.ocr.document_layout import DocumentLayoutAnalyzer
                layout_src = original_image if original_image is not None and original_image.shape[:2] == image.shape[:2] else image
                validity = self._htr.word_validity if self._htr is not None else None
                DocumentLayoutAnalyzer(validity).annotate(consolidated_blocks, layout_src)
            except Exception as e:
                logger.warning(f"Layout analysis failed: {e}")

        # Lines no recogniser could stand behind go to the reviewer instead of the text
        unread_lines = [{'reading': b['text'], 'confidence': b['confidence'], 'bbox': b['bbox'],
                         'normalized_bbox': b['normalized_bbox'], 'page': page_num}
                        for b in consolidated_blocks if b.get('_unread') and b.get('role') != 'signature']
        consolidated_blocks = [b for b in consolidated_blocks if not b.get('_unread') or b.get('role') == 'signature']

        # 5. Reconstruct 2D reading order and clean text
        sorted_blocks, raw_text = self.rebuilder.rebuild_order(consolidated_blocks)
        from app.ai.ocr.document_layout import resolve_applies_to
        resolve_applies_to(sorted_blocks)
        overall_conf = float(np.mean([b['confidence'] for b in sorted_blocks])) if sorted_blocks else 0.0

        # 5. Debug Artifacts
        if debug or os.environ.get('DEBUG_OCR', '').lower() in ('true', '1'):
            self._save_debug_artifacts(image, sorted_blocks, doc_name)

        return {
            'status': 'success',
            'document': doc_name,
            'page': page_num,
            'pages': 1,
            'image_dimensions': [w_img, h_img],
            'total_blocks': len(sorted_blocks),
            'overall_confidence': round(overall_conf, 4),
            'blocks': sorted_blocks,
            'raw_text': raw_text,
            'unread_lines': unread_lines,
            'reading_image': image  # the pixels the block boxes refer to (not part of the API response)
        }

    def process_region(
        self,
        image: np.ndarray,
        region_bbox: List[int],
        doc_name: str = 'snippet',
        input_mode: str = 'screen',
        preprocessing_mode: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Processes a focused sub-region / marquee snippet within a larger document.
        Applies resolution-preserving upscaling (2.5x) for small crops,
        runs line-level detection & recognition, and translates all bounding boxes
        back to the original global coordinates.
        """
        h_img, w_img = image.shape[:2]
        rx1, ry1, rx2, ry2 = region_bbox
        rx1, rx2 = max(0, min(rx1, rx2)), min(w_img, max(rx1, rx2))
        ry1, ry2 = max(0, min(ry1, ry2)), min(h_img, max(ry1, ry2))

        crop_w = rx2 - rx1
        crop_h = ry2 - ry1
        if crop_w < 10 or crop_h < 8:
            return {
                'status': 'error',
                'message': 'Selected region too small for text recognition',
                'document': doc_name,
                'pages': 1,
                'image_dimensions': [w_img, h_img],
                'total_blocks': 0,
                'overall_confidence': 0.0,
                'blocks': [],
                'raw_text': ''
            }

        snippet_crop = image[ry1:ry2, rx1:rx2]

        # Multi-scale upscale for screen snippets where font height may be small (12-24px)
        scale = 1.0
        if crop_h < 400 or input_mode in ('screen', 'digital'):
            scale = 2.5 if crop_h < 250 else 1.8
            upscaled_snippet = cv2.resize(snippet_crop, (0, 0), fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        else:
            upscaled_snippet = snippet_crop

        preproc_snippet = run_preprocessing_pipeline(upscaled_snippet, input_mode=input_mode, preprocessing_mode=preprocessing_mode)
        res = self.process_document(preproc_snippet, doc_name=doc_name, input_mode=input_mode, original_image=upscaled_snippet)

        # Unscale coordinates back to snippet space, then offset to global document coordinates
        for b in res.get('blocks', []):
            local_x1, local_y1, local_x2, local_y2 = b['bbox']
            ux1 = local_x1 / scale
            uy1 = local_y1 / scale
            ux2 = local_x2 / scale
            uy2 = local_y2 / scale

            gx1 = int(round(rx1 + ux1))
            gy1 = int(round(ry1 + uy1))
            gx2 = int(round(rx1 + ux2))
            gy2 = int(round(ry1 + uy2))

            b['bbox'] = [gx1, gy1, gx2, gy2]
            b['normalized_bbox'] = [
                round(float(gx1) / max(1, w_img), 5),
                round(float(gy1) / max(1, h_img), 5),
                round(float(gx2) / max(1, w_img), 5),
                round(float(gy2) / max(1, h_img), 5)
            ]
            b['width'] = gx2 - gx1
            b['height'] = gy2 - gy1

        res['region_bbox'] = [rx1, ry1, rx2, ry2]
        res['image_dimensions'] = [w_img, h_img]
        return res

    def _save_debug_artifacts(self, image: np.ndarray, blocks: List[Dict[str, Any]], doc_name: str):
        """Saves annotated debug image and block JSON for visual pipeline inspection."""
        try:
            debug_dir = os.path.join("outputs", "debug")
            os.makedirs(debug_dir, exist_ok=True)
            ts = int(time.time())
            safe_name = os.path.splitext(os.path.basename(doc_name))[0]

            annotated = image.copy()
            for b in blocks:
                x1, y1, x2, y2 = b['bbox']
                color = (0, 200, 0) if b.get('source') == 'printed' else (0, 140, 255)
                cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)
                cv2.putText(annotated, b['id'], (x1, max(12, y1 - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.4, color, 1)

            cv2.imwrite(os.path.join(debug_dir, f"{safe_name}_{ts}_lines.png"), annotated)
            with open(os.path.join(debug_dir, f"{safe_name}_{ts}_blocks.json"), 'w', encoding='utf-8') as f:
                json.dump(blocks, f, indent=2)
            logger.info(f"Saved debug artifacts to {debug_dir} for {doc_name}")
        except Exception as e:
            logger.warning(f"Failed to save debug artifacts: {e}")

    def _get_status(self, conf: float) -> str:
        if conf >= 0.90:
            return 'HIGH_CONFIDENCE'
        elif conf >= 0.60:
            return 'REVIEW_REQUIRED'
        else:
            return 'HUMAN_VERIFICATION_NEEDED'
