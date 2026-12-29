# MedIntel demo guide

Use synthetic or properly authorised documents only. `datasets/gold/` and `datasets/prescriptions/` have suitable
samples.

## Start

Run `run-medintel.cmd` (after `setup-windows.cmd` once). The window shows a loading screen while the models load,
then opens OCR Studio. No separate backend is needed.

## Walkthrough

1. **Upload** a page: PDF, PNG, JPEG, WEBP, BMP or TIFF.
2. **Choose preprocessing.** Balanced suits most pages. High contrast, Grayscale and No preprocessing are the
   alternatives.
3. **Run OCR.** Handwritten pages take longer, and the first page is slower still while the local AI loads.
4. **Compare the views.** "Formatted" is the clinical layout; "As read" keeps the order on the page.
5. **Read the page check.** It says how many critical fields passed and whether any line could not be read. It is
   shown apart from OCR confidence, because a confident reading can still be wrong.
6. **Review flagged words.** Pick a suggestion or keep the word. A word marked "AI corrected" asks "Is this
   correct?" and can be undone in one click.
7. **Confirm fields.** The Fields tab shows each value, the piece of the page it came from and why it needs
   checking.
8. **Read one region.** Draw a rectangle on an image and run Region OCR.
9. **Export.** Copy the text, download TXT or JSON, or create an expiring share link.

## What to say about accuracy

Quote [BENCHMARK.md](BENCHMARK.md), not one good page. Print is close to error-free, handwriting is not, and
critical fields need a person's confirmation.

## Not available yet

- An overlay inside the HIS, a floating toolbar and global hotkeys
- Screen capture in the desktop app: the button exists, but the shell refuses the permission it needs
- An installer that includes the OCR engine
