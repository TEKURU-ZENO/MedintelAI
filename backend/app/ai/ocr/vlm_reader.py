"""
Local vision-language model reader for handwritten lines both OCR engines struggle with.

The model sees the line image itself (not just OCR text), so it can resolve what a text-only corrector cannot.
It runs locally (default Qwen/Qwen3-VL-2B-Instruct, Apache-2.0) and only on lines the ensemble flags as
uncertain; its reading is accepted only through the anchored selection rule in htr_ensemble / ocr_engine
(it must stay close to what the ink supports). No patient data leaves the machine.

Environment:
  HTR_VLM          1 enables the VLM stage (default 0: opt-in, it needs ~4.5 GB of GPU memory)
  HTR_VLM_MODEL    model id or local path (default: the largest Qwen3-VL Instruct already downloaded, 8B > 4B > 2B)
  HTR_VLM_QUANT    4bit | 8bit | none (default: 4bit for models over 3B on a GPU, so an 8B fits in 8 GB next to TrOCR)
  HTR_VLM_EMBED_CPU  1 keeps the token-embedding table in system RAM (default: on for 4-bit models of 6B and more)
"""
import os
from typing import List, Optional, Sequence, Tuple

import numpy as np

DEFAULT_MODEL = "Qwen/Qwen3-VL-2B-Instruct"
PREFERRED_MODELS = ("Qwen/Qwen3-VL-8B-Instruct", "Qwen/Qwen3-VL-4B-Instruct", DEFAULT_MODEL)


# GPU memory a model needs to sit next to the OCR models (about 3 GB) without spilling: on Windows an overfull
# GPU does not fail, it pages into system memory and every page slows to a crawl. 8B in 4-bit is 4.2 GB and
# overflowed an 8 GB card on dense handwritten pages; 4B in 4-bit (about 2.6 GB) leaves headroom.
MIN_GPU_GB = {"Qwen/Qwen3-VL-8B-Instruct": 11.5, "Qwen/Qwen3-VL-4B-Instruct": 6.0}


def _gpu_gb() -> Optional[float]:
    try:
        import torch
        if torch.cuda.is_available():
            return torch.cuda.get_device_properties(0).total_memory / 2**30
    except Exception:
        pass
    return None


def cached_model() -> Optional[str]:
    """
    The largest preferred model already in the local Hugging Face cache that fits this GPU next to the OCR
    models, or None (nothing is downloaded here).
    """
    try:
        from huggingface_hub import try_to_load_from_cache
        gpu = _gpu_gb()
        for model_id in PREFERRED_MODELS:
            if gpu is not None and gpu < MIN_GPU_GB.get(model_id, 0.0):
                continue
            if isinstance(try_to_load_from_cache(model_id, "config.json"), str):
                return model_id
    except Exception:
        pass
    return None


def best_available_model() -> str:
    """The largest preferred model already downloaded, else the default (which would then be downloaded)."""
    return cached_model() or DEFAULT_MODEL


class _CpuEmbedding:
    """Token lookup kept in system RAM; only the looked-up rows go to the GPU (saves ~1.2 GB on an 8B model)."""

    def __new__(cls, embedding, device):
        import torch.nn as nn

        class CpuEmbedding(nn.Module):
            def __init__(self):
                super().__init__()
                self.inner = embedding
                self.target = device

            @property
            def weight(self):
                return self.inner.weight

            def forward(self, input_ids):
                return self.inner(input_ids.to("cpu")).to(self.target)

        return CpuEmbedding()


def _load_tensor(model_id: str, name: str):
    """One weight read straight from the model's safetensors files (local folder or Hugging Face cache)."""
    import json as _json
    from safetensors import safe_open
    if os.path.isdir(model_id):
        index = os.path.join(model_id, "model.safetensors.index.json")
    else:
        from huggingface_hub import try_to_load_from_cache
        index = try_to_load_from_cache(model_id, "model.safetensors.index.json")
    with open(index, "r", encoding="utf-8") as f:
        shard = _json.load(f)["weight_map"][name]
    with safe_open(os.path.join(os.path.dirname(index), shard), framework="pt", device="cpu") as f:
        return f.get_tensor(name)


def _size_billions(model_id: str) -> float:
    import re
    m = re.search(r"(\d+(?:\.\d+)?)B", model_id)
    return float(m.group(1)) if m else 0.0

PLAIN_PROMPT = ("Transcribe the handwritten text in this image exactly as written. Keep the original spelling, "
                "numbers, punctuation, units and medical abbreviations. Output only the transcription.")
HINT_PROMPT = ("Transcribe the handwritten text in this image exactly as written. Two OCR engines read it as:\n"
               "1) {a}\n2) {b}\nThey may both be wrong. Trust the image. Output only the correct transcription.")
CONTEXT_PROMPT = ("Transcribe the handwritten text in this image exactly as written. OCR engines read it as:\n{readings}\n"
                  "{context}They may be wrong. Trust the image and do not add words that are not visible. "
                  "Output only the transcription.")


class VLMLineReader:
    def __init__(self, model: Optional[str] = None, device: Optional[str] = None, max_new_tokens: int = 64):
        import torch
        from transformers import AutoModelForImageTextToText, AutoProcessor

        self.model_id = model or os.getenv("HTR_VLM_MODEL") or best_available_model()
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        dtype = torch.bfloat16 if self.device == "cuda" else torch.float32
        self.processor = AutoProcessor.from_pretrained(self.model_id)
        self.processor.tokenizer.padding_side = "left"
        quant = os.getenv("HTR_VLM_QUANT", "4bit" if self.device == "cuda" and _size_billions(self.model_id) > 3 else "none")
        self.quantization = quant if self.device == "cuda" and quant in ("4bit", "8bit") else "none"
        if self.quantization != "none":
            from transformers import BitsAndBytesConfig
            big = _size_billions(self.model_id) >= 6
            # The language model is quantised; the vision encoder stays in bf16 (the reading depends on it). On a
            # small model the output head stays bf16 too; on an 8B it is quantised and the embedding table is kept
            # in system RAM, so the model fits on an 8 GB GPU next to the OCR models.
            skip = ["visual"] if big else ["visual", "lm_head"]
            embed_cpu = os.getenv("HTR_VLM_EMBED_CPU", "1" if big else "0") == "1"
            embed_key = "model.language_model.embed_tokens"
            config = (BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True,
                                         bnb_4bit_compute_dtype=torch.bfloat16, llm_int8_skip_modules=skip + [embed_key],
                                         llm_int8_enable_fp32_cpu_offload=embed_cpu)
                      if self.quantization == "4bit" else
                      BitsAndBytesConfig(load_in_8bit=True, llm_int8_skip_modules=skip + [embed_key],
                                         llm_int8_enable_fp32_cpu_offload=embed_cpu))
            device_map = {embed_key: "cpu", "": 0} if embed_cpu else {"": 0}
            self.model = AutoModelForImageTextToText.from_pretrained(
                self.model_id, dtype=dtype, quantization_config=config, device_map=device_map).eval()
            if embed_cpu:
                lm = self.model.model.language_model
                table = torch.nn.Embedding.from_pretrained(_load_tensor(self.model_id, embed_key + ".weight"), freeze=True)
                lm.embed_tokens = _CpuEmbedding(table, torch.device("cuda", 0))
            self.embed_on_cpu = embed_cpu
        else:
            self.model = AutoModelForImageTextToText.from_pretrained(self.model_id, dtype=dtype).to(self.device).eval()
            self.embed_on_cpu = False
        self.max_new_tokens = max_new_tokens

    # A crop larger than this is scaled down before the model sees it: image tokens grow with the area, and a
    # tall block from a phone photo could otherwise need thousands of them and run an 8 GB GPU out of memory
    MAX_PIXELS = int(os.getenv("HTR_VLM_MAX_PIXELS", "800000"))
    MAX_SIDE = 2000
    MIN_FREE_BYTES = int(float(os.getenv("HTR_VLM_MIN_FREE_GB", "1.0")) * 2**30)

    @classmethod
    def _pil(cls, crop: np.ndarray):
        import cv2
        from PIL import Image
        pil = Image.fromarray(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB) if crop.ndim == 3 else crop)
        if pil.height < 32:
            pil = pil.resize((max(32, int(pil.width * 32 / pil.height)), 32))
        scale = min(1.0, (cls.MAX_PIXELS / max(1, pil.width * pil.height)) ** 0.5, cls.MAX_SIDE / max(pil.size))
        if scale < 1.0:
            pil = pil.resize((max(32, int(pil.width * scale)), max(32, int(pil.height * scale))), Image.LANCZOS)
        return pil

    def _room(self) -> bool:
        """Enough free GPU memory for another pass; otherwise the AI step is skipped rather than risking the GPU."""
        if self.device != "cuda":
            return True
        import torch
        torch.cuda.empty_cache()
        free, _total = torch.cuda.mem_get_info()
        return free >= self.MIN_FREE_BYTES

    def score(self, crop: np.ndarray, prompt: str, candidates: Sequence[str]) -> List[float]:
        """
        Log-probability of each candidate as the complete answer to `prompt` about the image (teacher forcing,
        including the end-of-answer token, so a candidate that stops early is not favoured). The model can
        only rank the given strings; it cannot write a new one.
        """
        import torch

        if not candidates:
            return []
        if not self._room():
            raise RuntimeError("not enough free GPU memory for the local AI check")
        image = self._pil(crop)
        user = [{"role": "user", "content": [{"type": "image", "image": image}, {"type": "text", "text": prompt}]}]
        prefix = self.processor.apply_chat_template([user], tokenize=True, add_generation_prompt=True,
                                                    return_dict=True, return_tensors="pt")
        start = prefix["input_ids"].shape[1]
        convs = [user + [{"role": "assistant", "content": [{"type": "text", "text": c}]}] for c in candidates]
        tok = self.processor.tokenizer
        side = tok.padding_side
        tok.padding_side = "left"  # every row ends at the same position, so only the answer's logits are needed
        try:
            inputs = self.processor.apply_chat_template(convs, tokenize=True, add_generation_prompt=False,
                                                        return_dict=True, return_tensors="pt", padding=True)
        finally:
            tok.padding_side = side
        ids = inputs["input_ids"]
        total = ids.shape[1]
        lengths = inputs["attention_mask"].sum(dim=1).tolist()
        keep = int(max(lengths)) - start + 1  # logits from the position before the first answer token to the end
        inputs = inputs.to(self.device)
        try:
            with torch.inference_mode():
                logits = self.model(**inputs, logits_to_keep=keep).logits[:, -keep:].float()
        except torch.OutOfMemoryError:
            del inputs
            torch.cuda.empty_cache()
            raise RuntimeError("the local AI check ran out of GPU memory on this line")
        logp = torch.log_softmax(logits, dim=-1).cpu()
        del logits
        end_id = tok.convert_tokens_to_ids("<|im_end|>")
        first_kept = total - keep
        scores = []
        for row, length in enumerate(lengths):
            offset = total - int(length)
            own = ids[row, offset:]
            stop = int(length) - 1
            ends = (own[start:] == end_id).nonzero().flatten()
            if ends.numel():
                stop = start + int(ends[0])  # up to and including the end of the answer
            score = 0.0
            for pos in range(start, stop + 1):
                score += float(logp[row, offset + pos - 1 - first_kept, int(own[pos])])
            scores.append(score)
        if self.device == "cuda":
            torch.cuda.empty_cache()
        return scores

    @staticmethod
    def context_prompt(readings: Sequence[str], context: Sequence[str] = ()) -> str:
        """Prompt with the OCR readings of the line and the lines around it (to resolve words, not to copy)."""
        listed = "\n".join(f"{i}) {r}" for i, r in enumerate(readings, 1))
        nearby = "Neighbouring lines, for context only: " + " / ".join(context) + "\n" if context else ""
        return CONTEXT_PROMPT.format(readings=listed, context=nearby)

    def read(self, crops: Sequence[np.ndarray], hints: Optional[Sequence[Tuple[str, str]]] = None,
             batch_size: int = 8, prompts: Optional[Sequence[str]] = None,
             max_new_tokens: Optional[int] = None) -> List[Tuple[str, float]]:
        """Returns (text, mean token probability) per BGR crop; `prompts` gives each crop its own prompt."""
        import torch

        results: List[Tuple[str, float]] = []
        for start in range(0, len(crops), batch_size):
            chunk = crops[start: start + batch_size]
            if not self._room():
                results += [("", 0.0)] * len(chunk)  # no reading: the callers propose nothing for these lines
                continue
            convs = []
            for k, crop in enumerate(chunk):
                pil = self._pil(crop)
                prompt = PLAIN_PROMPT
                if hints is not None:
                    a, b = hints[start + k]
                    prompt = HINT_PROMPT.format(a=a or "(empty)", b=b or "(empty)")
                if prompts is not None:
                    prompt = prompts[start + k]
                convs.append([{"role": "user", "content": [{"type": "image", "image": pil}, {"type": "text", "text": prompt}]}])
            inputs = self.processor.apply_chat_template(
                convs, tokenize=True, add_generation_prompt=True, return_dict=True, return_tensors="pt", padding=True
            ).to(self.device)
            try:
                with torch.inference_mode():
                    out = self.model.generate(**inputs, max_new_tokens=max_new_tokens or self.max_new_tokens,
                                              do_sample=False, return_dict_in_generate=True, output_scores=True)
            except torch.OutOfMemoryError:
                del inputs
                torch.cuda.empty_cache()
                results += [("", 0.0)] * len(chunk)
                continue
            new_tokens = out.sequences[:, inputs["input_ids"].shape[1]:]
            texts = self.processor.batch_decode(new_tokens, skip_special_tokens=True)
            probs = torch.stack([torch.softmax(s.float(), dim=-1).max(dim=-1).values for s in out.scores], dim=1)
            pad = self.processor.tokenizer.pad_token_id
            for row, text in enumerate(texts):
                valid = new_tokens[row] != pad
                p = probs[row][valid[: probs.shape[1]]]
                conf = float(torch.exp(torch.log(p.clamp_min(1e-6)).mean())) if p.numel() else 0.0
                results.append((text.strip().strip('"').strip(), round(conf, 4)))
            if self.device == "cuda":
                torch.cuda.empty_cache()
        return results
