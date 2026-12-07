import base64
import io
import os
import re
from typing import Optional

import fitz
import pytesseract
from fastapi import FastAPI, Header, HTTPException
from PIL import Image, ImageOps
from pydantic import BaseModel, Field

app = FastAPI(title="FreeTaxFiler Document Preparation API", version="1.0.0")
API_KEY = os.getenv("DOCUMENT_PROCESSOR_API_KEY", "")
MAX_FILE_BYTES = int(os.getenv("MAX_FILE_BYTES", str(50 * 1024 * 1024)))
MAX_PAGES_TO_RENDER = max(1, int(os.getenv("MAX_PAGES_TO_RENDER", "45")))
RENDER_DPI = int(os.getenv("RENDER_DPI", "180"))
OCR_LANG = os.getenv("OCR_LANG", "eng")


class ProcessRequest(BaseModel):
    file_base64: str
    file_name: str = "upload"
    mime_type: Optional[str] = None


def check_auth(x_api_key: Optional[str]):
    if API_KEY and x_api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Invalid processor API key")


def image_to_text(img: Image.Image) -> str:
    try:
        return pytesseract.image_to_string(img, lang=OCR_LANG, config="--psm 3").strip()
    except Exception as exc:
        return f"[OCR unavailable: {type(exc).__name__}]"


def orient_image(img: Image.Image) -> Image.Image:
    img = ImageOps.exif_transpose(img)
    # OSD is best-effort; some clean images do not contain enough text for orientation detection.
    try:
        osd = pytesseract.image_to_osd(img, lang=OCR_LANG)
        match = re.search(r"Rotate:\s+(\d+)", osd)
        if match:
            rotation = int(match.group(1)) % 360
            if rotation:
                img = img.rotate(-rotation, expand=True)
    except Exception:
        pass
    return img.convert("RGB")


def encode_page(img: Image.Image, page_number: int, source_text: str, page_type: str):
    # Bound output dimensions to protect n8n memory while retaining tax-form readability.
    max_side = 4200
    if max(img.size) > max_side:
        scale = max_side / max(img.size)
        img = img.resize((int(img.width * scale), int(img.height * scale)), Image.Resampling.LANCZOS)
    ocr_text = image_to_text(img)
    combined = "\n".join(x for x in [source_text.strip(), ocr_text.strip()] if x)
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=92, optimize=True)
    return {
        "page_number": page_number,
        "image_base64": base64.b64encode(out.getvalue()).decode("ascii"),
        "mime_type": "image/jpeg",
        "page_text": combined,
        "page_source": page_type,
        "ocr_used": True
    }


@app.get("/health")
def health():
    return {"ok": True, "service": "freetaxfiler-document-processor"}


@app.post("/process")
def process_document(payload: ProcessRequest, x_api_key: Optional[str] = Header(default=None)):
    check_auth(x_api_key)
    try:
        raw = base64.b64decode(payload.file_base64, validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="file_base64 is not valid base64")

    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    if len(raw) > MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail=f"File exceeds {MAX_FILE_BYTES} byte limit")

    filename = payload.file_name or "upload"
    ext = os.path.splitext(filename.lower())[1]
    mime = (payload.mime_type or "").lower()
    pages = []
    warnings = []
    is_pdf = raw.startswith(b"%PDF-") or ext == ".pdf" or "pdf" in mime

    try:
        if is_pdf:
            doc = fitz.open(stream=raw, filetype="pdf")
            if doc.needs_pass:
                raise HTTPException(status_code=422, detail="Password-protected PDF cannot be processed without its password")
            if doc.page_count == 0:
                raise HTTPException(status_code=422, detail="PDF contains no pages")
            total_pdf_pages = doc.page_count
            pages_to_process = min(total_pdf_pages, MAX_PAGES_TO_RENDER)

            # Regenerate appearances only on pages that will actually be rendered.
            widget_count = 0
            xfa_detected = False
            try:
                catalog = doc.pdf_catalog()
                catalog_obj = doc.xref_object(catalog)
                xfa_detected = "/XFA" in catalog_obj
            except Exception:
                pass

            for page_index in range(pages_to_process):
                page = doc.load_page(page_index)
                try:
                    widgets = list(page.widgets() or [])
                    for widget in widgets:
                        try:
                            widget.update()
                            widget_count += 1
                        except Exception as exc:
                            warnings.append(f"Page {page.number + 1}: form widget appearance update failed: {type(exc).__name__}")
                except Exception:
                    pass

            if xfa_detected:
                warnings.append("XFA form detected. Dynamic XFA content may not be fully rendered by this processor; verify the output image.")

            # Save/reopen after widget appearance regeneration to ensure updated appearances are used.
            try:
                repaired = doc.tobytes(garbage=4, deflate=True)
                doc.close()
                doc = fitz.open(stream=repaired, filetype="pdf")
            except Exception as exc:
                warnings.append(f"Could not rewrite PDF after form appearance update: {type(exc).__name__}")

            zoom = RENDER_DPI / 72.0
            matrix = fitz.Matrix(zoom, zoom)
            for index in range(pages_to_process):
                page = doc.load_page(index)
                pix = page.get_pixmap(matrix=matrix, alpha=False, annots=True)
                img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
                native_text = page.get_text("text") or ""
                pages.append(encode_page(img, index + 1, native_text, "pdf"))
            doc.close()
            source_type = "pdf"
            form_fields_detected = widget_count > 0
        else:
            # Accept JPEG/JPG/PNG and image formats Pillow can safely decode.
            try:
                img = Image.open(io.BytesIO(raw))
                img = orient_image(img)
            except Exception as exc:
                raise HTTPException(status_code=415, detail=f"Unsupported or unreadable image format: {type(exc).__name__}")
            pages.append(encode_page(img, 1, "", "image"))
            source_type = "image"
            form_fields_detected = False

    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Document processing failed: {type(exc).__name__}: {str(exc)[:300]}")

    return {
        "success": True,
        "source_file_name": filename,
        "source_type": source_type,
        "page_count": len(pages),
        "total_source_pages": total_pdf_pages if is_pdf else 1,
        "pages_truncated": (total_pdf_pages > len(pages)) if is_pdf else False,
        "page_limit_applied": MAX_PAGES_TO_RENDER if is_pdf else 1,
        "form_fields_detected": form_fields_detected,
        "warnings": warnings,
        "pages": pages
    }
