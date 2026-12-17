import os
import json
import tempfile
from typing import Dict, Any, List, Union, Optional
import numpy as np

from app.ai.utils.logger import get_logger
from app.ai.preprocessing.preprocessing_pipeline import run_preprocessing_pipeline
from app.ai.ocr.ocr_engine import MedIntelOCREngine
from app.schemas.document import ProcessedDocument, SourceType
from app.services.document_processing_service import DocumentProcessingService
from app.services.crop_service import CropService
from app.schemas.document import CropRegion

logger = get_logger(__name__)


def blocks_text(blocks: List[Dict[str, Any]], page_count: int = 1) -> str:
    """The page text rebuilt from blocks the way reading-order reconstruction writes it (after text corrections)."""
    pages: Dict[int, Dict[int, List[str]]] = {}
    for b in sorted(blocks, key=lambda b: (b.get('page', 1), b.get('reading_order', 0))):
        if b.get('text'):
            row = b.get('line_number', b.get('reading_order', 0))
            pages.setdefault(b.get('page', 1), {}).setdefault(row, []).append(b['text'].strip())
    out = []
    for num, rows in pages.items():
        text = "\n".join("  ".join(parts) for parts in rows.values()).strip()
        if text:
            out.append(f"--- Page {num} ---\n{text}" if page_count > 1 else text)
    return "\n\n".join(out)

class PipelineController:
    """
    General-Purpose Medical Document Pipeline Controller.
    Accepts arbitrary documents (Image files, image bytes, or multi-page PDFs),
    runs OpenCV preprocessing, hybrid OCR extraction, reading-order reconstruction,
    and structured JSON + .txt export.
    """
    def __init__(self, config: Dict[str, Any] = None):
        self.config = config or {}
        self.preprocess_config = self.config.get("preprocessing", {})
        self.ocr_engine = MedIntelOCREngine()
        self.document_processor = DocumentProcessingService()
        self.crop_service = CropService()
        # The desktop app points MEDINTEL_DATA_DIR at its per-user data folder, so results are not left in
        # the shared temp folder; without it the previous temp locations are kept
        data_dir = os.getenv("MEDINTEL_DATA_DIR") or tempfile.gettempdir()
        self.output_dir = os.path.join(data_dir, "medintel_json")
        self.txt_output_dir = os.path.join(data_dir, "medintel_txt")

    def process_document(
        self,
        document_input: Union[str, bytes, np.ndarray, ProcessedDocument],
        doc_name: str = "document",
        output_json_path: Optional[str] = None,
        output_txt_path: Optional[str] = None,
        input_mode: str = "auto",
        source_type: Optional[SourceType] = None,
        preprocessing_mode: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Processes an uploaded medical document (image or multi-page PDF).
        Executes preprocessing, hybrid OCR routing, 2D reading order reconstruction,
        and saves JSON + .txt artifacts.
        """
        logger.info(f"Ingesting document: {doc_name} (mode: {input_mode})")
        if input_mode == 'auto' and ('screen' in doc_name.lower() or doc_name.lower().endswith('.pdf')):
            input_mode = 'screen' if 'screen' in doc_name.lower() else 'digital'

        document = document_input if isinstance(document_input, ProcessedDocument) else self.document_processor.process(document_input, doc_name, source_type)
        pages = [page for page in document.pages if page.image is not None]
        if not pages:
            from app.core.document_errors import DocumentProcessingError
            failed_code = document.pages[0].metadata.error_code if document.pages else None
            status_code = 413 if failed_code in {"PDF_RENDER_LIMIT_EXCEEDED", "IMAGE_TOO_LARGE", "DOCUMENT_TOO_LARGE"} else 422
            raise DocumentProcessingError(failed_code or "PDF_RENDER_ERROR", "No document pages could be rendered.", status_code)

        all_blocks = []
        page_texts = []
        confidences = []
        reading_images = {}
        unread_lines = []

        for page in pages:
            page_num = page.metadata.page_number
            # Turn sideways / upside-down pages (no EXIF tag to say so) upright before anything reads them
            rotation = self.ocr_engine.page_rotation(page.image) if input_mode != 'screen' else 0
            if rotation:
                from app.ai.ocr.page_orientation import rotate
                page.image = rotate(page.image, rotation)
                page.metadata.height, page.metadata.width = page.image.shape[:2]
                page.metadata.rotation = ((page.metadata.rotation or 0) + rotation) % 360
                logger.info(f'Page {page_num} turned {rotation} degrees clockwise to read upright')
            page_img = page.image
            # 1. Appropriate Preprocessing (Screen / Digital vs Scanned Paper)
            clean_page = run_preprocessing_pipeline(
                page_img, self.preprocess_config, input_mode=input_mode,
                preprocessing_mode=preprocessing_mode
            )
            
            # 2. General-Purpose OCR Engine Execution
            page_result = self.ocr_engine.process_document(
                clean_page, doc_name=doc_name, page_num=page_num, input_mode=input_mode, original_image=page_img
            )
            
            reading_images[page_num] = page_result.pop('reading_image', page_img)
            unread_lines += page_result.get('unread_lines', [])
            # Tag blocks with page number
            for b in page_result.get('blocks', []):
                b['page'] = page_num
                all_blocks.append(b)
                confidences.append(b['confidence'])
                
            p_text = page_result.get('raw_text', '').strip()
            if p_text:
                if document.metadata.page_count > 1:
                    page_texts.append(f"--- Page {page_num} ---\n{p_text}")
                else:
                    page_texts.append(p_text)

        overall_conf = float(np.mean(confidences)) if confidences else 0.0
        combined_raw_text = "\n\n".join(page_texts)

        # Generate image preview (base64) of the first page for frontend visualization
        image_preview = None
        image_dimensions = [800, 600]
        if pages:
            try:
                import cv2
                import base64
                h_p, w_p = pages[0].image.shape[:2]
                image_dimensions = [w_p, h_p]
                _, buf = cv2.imencode('.jpg', pages[0].image)
                image_preview = f"data:image/jpeg;base64,{base64.b64encode(buf).decode('utf-8')}"
            except Exception as e:
                logger.warning(f"Failed to generate image preview base64: {e}")

        final_result = {
            'status': 'success',
            'document': doc_name,
            'pages': document.metadata.page_count,
            'image_preview': image_preview,
            'image_dimensions': image_dimensions,
            'total_blocks': len(all_blocks),
            'overall_confidence': round(overall_conf, 4),
            'blocks': all_blocks,
            'raw_text': combined_raw_text,
            'document_metadata': document.metadata.model_dump(mode='json'),
            'page_metadata': [page.metadata.model_dump(mode='json') for page in document.pages],
            'provenance': [item.model_dump(mode='json') for item in document.provenance],
            'structured': self.ocr_engine.extract_structured(all_blocks)
        }
        final_result['review_summary'] = self.ocr_engine.review_blocks(all_blocks)
        final_result['unread_lines'] = unread_lines
        if unread_lines:
            final_result['review_summary']['unread_lines'] = len(unread_lines)
        ai_suggestions = self.ocr_engine.suggest_words(all_blocks, reading_images)
        if ai_suggestions:
            final_result['review_summary']['ai_suggestions'] = ai_suggestions
        ai_corrected = getattr(self.ocr_engine, 'ai_corrected', 0)
        if ai_corrected:
            # Jumbled words the local AI corrected (HTR_AI_CORRECT=1): the text and facts follow the corrected
            # lines; each change stays flagged "is this correct?" with the original word one click away
            final_result['review_summary']['ai_corrected'] = ai_corrected
            final_result['raw_text'] = combined_raw_text = blocks_text(all_blocks, document.metadata.page_count)
            final_result['structured'] = self.ocr_engine.extract_structured(all_blocks)
        # Field-level evidence (raw / suggested / confirmed values, source box, review reasons) and the page
        # verdict that keeps OCR confidence, failed field checks and unread lines apart
        try:
            from app.ai.ocr.field_evidence import EvidenceBuilder, document_reliability
            final_result['fields'] = EvidenceBuilder().build(all_blocks, final_result['structured'],
                                                             second_read=self._second_reader(reading_images))
            # Local AI check (HTR_FIELD_CHECK=1): a vision-language model ranks each critical field's candidates
            field_check = self.ocr_engine.check_fields(final_result['fields'], reading_images)
            if field_check:
                final_result['review_summary']['ai_field_check'] = field_check
            final_result['reliability'] = document_reliability(all_blocks, final_result['fields'], unread_lines,
                                                               final_result['review_summary'])
        except Exception as e:
            logger.warning(f"Field evidence failed: {e}")
            final_result['fields'], final_result['reliability'] = [], None
        formatted = self.ocr_engine.format_document(all_blocks, final_result['structured'])
        final_result['formatted_text'] = formatted or combined_raw_text
        final_result['sections'] = self.ocr_engine.format_sections(all_blocks, final_result['structured'])

        # Opt-in clinician-feedback dataset (OCR_FEEDBACK_DATASET=1): keep page images + boxes for corrections
        from app.services.feedback_service import record_extraction
        record_extraction(doc_name, [page.image for page in pages], all_blocks)

        # 3. Export JSON and .txt files safely
        base_name = os.path.splitext(doc_name)[0]
        if output_json_path is None:
            output_json_path = os.path.join(self.output_dir, f"{base_name}.json")
        if output_txt_path is None:
            output_txt_path = os.path.join(self.txt_output_dir, f"{base_name}.txt")

        try:
            os.makedirs(os.path.dirname(output_json_path), exist_ok=True)
            with open(output_json_path, 'w', encoding='utf-8') as f:
                json.dump(final_result, f, indent=2)
            logger.info(f"Saved OCR JSON to {output_json_path}")
        except Exception as e:
            logger.warning(f"Could not persist JSON file ({e}), continuing in-memory.")

        try:
            os.makedirs(os.path.dirname(output_txt_path), exist_ok=True)
            with open(output_txt_path, 'w', encoding='utf-8') as f:
                f.write(combined_raw_text)
            logger.info(f"Saved plain text .txt to {output_txt_path}")
        except Exception as e:
            logger.warning(f"Could not persist .txt file ({e}), continuing in-memory.")

        return final_result

    def _second_reader(self, reading_images: Dict[int, np.ndarray]):
        """
        Reads one line with the handwriting recogniser, for critical fields that only the printed reader saw:
        a confident misread digit ("70 mg" for "10 mg") gets a second opinion. None without the model.
        """
        engine = self.ocr_engine
        if getattr(engine, '_trocr_model', None) is None:
            return None

        def read(block):
            if 'trocr' in str(block.get('text_provenance') or '') or block.get('readings'):
                return None  # already read by both, or by the handwriting reader itself
            image = reading_images.get(block.get('page', 1))
            if image is None or not block.get('bbox'):
                return None
            x0, y0, x1, y1 = (int(round(v)) for v in block['bbox'][:4])
            pad = int(0.1 * max(1, y1 - y0))
            h, w = image.shape[:2]
            crop = image[max(0, y0 - pad):min(h, y1 + pad), max(0, x0 - pad):min(w, x1 + pad)]
            if crop.size == 0:
                return None
            with engine._gpu_pass:
                text, _conf = engine._trocr_recognize(crop)
            return text or None
        return read

    def process_image(self, image_path: str, output_path: str = None) -> Dict[str, Any]:
        """Backward-compatible alias for process_document."""
        doc_name = os.path.basename(image_path) if isinstance(image_path, str) else "document"
        return self.process_document(image_path, doc_name=doc_name, output_json_path=output_path)

    def process_region(
        self,
        document_input: Union[str, bytes, np.ndarray],
        region_bbox: List[int],
        doc_name: str = "snippet",
        input_mode: str = "screen",
        source_type: Optional[SourceType] = None,
        preprocessing_mode: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Processes a focused region using the shared strict crop and coordinate utilities.
        """
        document = self.document_processor.process(document_input, doc_name, source_type)
        if not document.pages or document.pages[0].image is None:
            from app.core.document_errors import DocumentProcessingError
            failed_code = document.pages[0].metadata.error_code if document.pages else None
            status_code = 413 if failed_code in {"PDF_RENDER_LIMIT_EXCEEDED", "IMAGE_TOO_LARGE", "DOCUMENT_TOO_LARGE"} else 422
            raise DocumentProcessingError(failed_code or "PDF_RENDER_ERROR", "The first page could not be rendered.", status_code)
        page = document.pages[0]
        x1, y1, x2, y2 = region_bbox
        crop = self.crop_service.crop(page.image, CropRegion(x=x1, y=y1, width=x2 - x1, height=y2 - y1))
        result = self.process_document(
            crop, doc_name=doc_name, input_mode=input_mode,
            preprocessing_mode=preprocessing_mode
        )
        for block in result.get('blocks', []):
            bx1, by1, bx2, by2 = block['bbox']
            bx1, by1, bx2, by2 = bx1 + x1, by1 + y1, bx2 + x1, by2 + y1
            block['bbox'] = [bx1, by1, bx2, by2]
            block['normalized_bbox'] = [round(bx1 / page.metadata.width, 5), round(by1 / page.metadata.height, 5),
                                        round(bx2 / page.metadata.width, 5), round(by2 / page.metadata.height, 5)]
        result['image_dimensions'] = [page.metadata.width, page.metadata.height]
        result['region_bbox'] = [x1, y1, x2, y2]
        result['document'] = doc_name
        result['pages'] = 1
        result['document_metadata'] = document.metadata.model_dump(mode='json')
        result['page_metadata'] = [page.metadata.model_dump(mode='json')]
        result['provenance'] = [item.model_dump(mode='json') for item in document.provenance[:1]]
        return result
