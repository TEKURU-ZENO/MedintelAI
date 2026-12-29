# MedIntel development history

| When (2026) | Milestone | Result |
| :--- | :--- | :--- |
| September | First OCR pipeline: FastAPI, RapidOCR for print, TrOCR for handwriting | Reads a page end to end |
| September | Any document type, PDF input, reading order, text export | No longer tied to prescription forms |
| September | Text overlay on the page, click to copy, region selection | Results can be checked against the page |
| September | Fragmentation fix | Digital pages read as whole lines |
| October | Print tuning, handwriting augmentation, layout experiments, benchmark scripts | Repeatable measurements |
| October | Desktop app replaces the website | Runs locally on Windows |
| October | Fine-tuned handwriting model (small, then base, then large) and PP-OCRv6 | Largest accuracy gain on handwriting |
| November | Clinical section template, choice between two readings, word review | Formatted text and flagged words |
| November | Messy cursive: line following, reader fusion | Cursive character error 16.9% to 13.6% |
| December | Private desktop engine, field evidence, regression gate | Each field shows its source and checks |
| December | Local AI field check and correct-then-flag | No wrong critical field passed unflagged on the labelled pages |
| December | Removed the code and documents of an unrelated earlier project | The repository holds only MedIntel |

## Lessons kept from the work

- **Do not shrink or binarise digital pages.** Early versions resized every page to 800 px high and applied a
  fixed black-and-white threshold. That destroyed font edges and split a one-page document into 100 fragments.
  Pages now keep their resolution up to 4096 px, and digital pages are never binarised.
- **Read whole lines.** Recognising word fragments one by one loses the context the models need.
- **A better score can hide a dangerous change.** Unguarded word fusion raised the average but turned "Patient"
  into "Parent". Anything that rewrites text is checked by reading the prescription changes.
- **AI may propose, not decide.** Left free, the local AI misspelled drug names and changed a correct age.
  Numbers are now off limits, and every AI change asks for confirmation.
- **Leave GPU memory headroom.** On Windows an overfull card spills into system memory and slows to a crawl
  instead of failing, so the AI model is chosen by card size and skips a step when memory is low.
