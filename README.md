# FreeTaxFiler Agent 3 — robust document workflow

## What this package contains
- `workflow.json`: n8n workflow import template.
- `processor/`: a small FastAPI document-preparation service for Coolify.
- The processor accepts PDF, JPG/JPEG and PNG uploads, regenerates AcroForm widget appearances where supported, renders every PDF page, extracts native PDF text, runs Tesseract OCR, corrects image EXIF orientation, and returns page images plus text.
- The n8n workflow runs the existing extraction prompt page-by-page and then consolidates page results into one document-level JSON object before calling the existing save endpoint.

## Deploy the processor in Coolify
1. Create a Git repository containing the `processor` directory.
2. In Coolify, create an Application from that repository and set the build pack to Dockerfile, with the Dockerfile path `processor/Dockerfile` and build context `processor`.
3. Set environment variables:
   - `DOCUMENT_PROCESSOR_API_KEY` = a long random secret (recommended)
   - `MAX_FILE_BYTES` = `52428800`
   - `MAX_PAGES_TO_RENDER` = `45`
   - `RENDER_DPI` = `180`
   - `OCR_LANG` = `eng`
4. Expose port `8000` and enable HTTPS/domain.
5. Test `https://YOUR-PROCESSOR-DOMAIN/health`; expected `{"ok":true,...}`.

## Configure the n8n workflow
1. Import `workflow.json`.
2. In `Prepare Processor Request`, change `PROCESSOR_URL` to your processor's `/process` URL and set the same API key in `PROCESSOR_API_KEY`.
3. Re-select your existing OpenRouter credential on both OpenRouter Chat Model nodes if n8n does not preserve it on import.
4. Re-select your existing HTTP Basic Auth credential on `Save Document`.
5. Confirm the webhook receives the uploaded file in binary property `income`. If your uploader uses a different multipart field name, change `BINARY_FIELD` in the `Validate and Encode Upload` node.
6. Keep the save API URL as the existing `https://aiustax.com/api/n8n/document/save`, unless your endpoint has changed.
7. Activate the workflow and use its Production URL.

## Supported input behavior
- JPG/JPEG/PNG: EXIF orientation normalization, OCR and page image output.
- Text/searchable PDF: native text extraction plus rendered page image and OCR.
- Scanned/image-only PDF: only the first configured number of pages rendered and OCR'd.
- AcroForm PDF: attempts to regenerate widget appearances and render them into the page image.
- Multi-page PDF: each page is analyzed separately, then the page results are consolidated.

## Important limits
No software pipeline can guarantee correct extraction from every possible file. Password-protected PDFs need a password; damaged files may fail; dynamic XFA forms, unusual embedded fonts, unsupported image codecs, handwriting, extremely faint scans, and very large files may require manual review. The processor flags XFA detection. Keep `unclear_fields` and warnings in the final JSON and never treat low-confidence extraction as verified.


## Adjustable PDF page rendering limit
Set `MAX_PAGES_TO_RENDER` in the Coolify application's runtime environment variables. Default: `45`. The processor renders, OCRs, and returns only the first N PDF pages. For example, `10` returns pages 1–10, `35` returns pages 1–35, and `45` returns pages 1–45. A PDF with 1,000 or more pages will still return only the first configured N pages, subject to the upload-size and PDF-reader limits. The response includes `total_source_pages`, `page_count`, `pages_truncated`, and `page_limit_applied`. JPG/PNG inputs remain a single image and are not affected by this PDF page limit. After changing the variable in Coolify, save and redeploy/restart the application.
