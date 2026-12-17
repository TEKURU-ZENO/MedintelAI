# Field evidence and review routing

The OCR text alone does not say whether a dose is right. Every fact the extraction finds (patient details,
each medicine's drug / strength / frequency / duration, lab values, allergies, form key-values) is returned as a
field with its evidence, so the HIS and the reviewer can see where it came from and whether any check failed.

## Response contract (additive)

`POST /ocr/extract` keeps every existing field (`text`, `blocks`, `overall_confidence`, `formatted_text`, ...)
and adds:

| Key | What it is |
| :--- | :--- |
| `fields` | One entry per extracted fact (below) |
| `reliability` | The page verdict, with OCR confidence, field checks and unread lines kept apart |

### A field

```json
{
  "id": "medication_1.drug",
  "category": "medication",
  "field_name": "drug",
  "critical": true,
  "raw_value": "Amoxcilin",
  "normalized_value": "Amoxicillin",
  "confirmed_value": null,
  "value": "Amoxicillin",
  "source_page": 1,
  "source_bbox": [120, 340, 610, 375],
  "normalized_bbox": [0.09, 0.21, 0.47, 0.23],
  "source_blocks": ["b7"],
  "source_text": "Tab Amoxcilin 500mg 1-0-1",
  "engine": "trocr+lm",
  "recognition_confidence": 0.72,
  "alternatives": ["Amoxcilin"],
  "review_reasons": ["Line read with low confidence (72%)",
                     "Read as \"Amoxcilin\"; spelling was corrected automatically"],
  "verification_status": "needs_review"
}
```

Three values are kept apart, so a terminology guess never silently replaces what was written:

- `raw_value`: what the recogniser read, with automatic spelling corrections undone.
- `normalized_value`: what correction or the drug list proposes. It is `null` when it agrees with the reading.
- `confirmed_value`: what a reviewer approved. The engine never sets it.

`value` is the text the pipeline currently shows (the line text after correction), kept for compatibility.

`verification_status` takes one of three values:

- `needs_review`: an automated check failed.
- `unverified`: every check passed, but nobody has confirmed the value.
- `confirmed`: a reviewer approved it. The client sets this status, not the engine.

### What routes a field to review

A critical field (identity, drug, strength, frequency, duration, route, lab value / unit / range, allergies)
goes to review on any of:

- its line was read below `CRITICAL_CONF` confidence
- the other recogniser read the value differently. A line that only the printed reader saw is re-read with
  the handwriting recogniser. A reading that is impossible for the field (a date like "2024-12-76", an age
  over 120) or not comparable at all is ignored, and a drug read exactly as a listed drug is settled by the list
- a word in it was auto-corrected, or matched to the drug list only approximately
- the two recognisers read a word in it differently, or it is an unknown word
- the medicine failed validation (strength unit vs form, frequency 0-0-0, implausible duration, unknown drug)
- the whole line is marked for checking
- its dose was read from a line more than two lines away from its medicine (possible wrong association)
- its source line could not be found

Non-critical fields (doctor, weight, timing, other key-values) go to review only on low confidence or a
flagged word.

### Local AI field check

With `HTR_FIELD_CHECK=1` on a CUDA GPU, a local vision-language model checks every critical field
(`app/ai/ocr/field_ranker.py`). It **ranks** readings. By itself it never writes the value; with
`HTR_AI_CORRECT=1` (see "Correct, then flag" below) it puts its reading in and asks the reviewer to confirm it.

The desktop app turns it on by default; set `HTR_FIELD_CHECK=0` before starting the app to turn it off.
The API server on its own keeps it off unless the variable is set. It runs only when a Qwen3-VL model is
already in the local Hugging Face cache (or `HTR_VLM_MODEL` names one), so turning it on never starts a
download. Without a GPU or a downloaded model it is skipped and the page goes through the usual checks.
The first page after start-up takes about 45 s longer while the model loads.

1. It looks at the field's line and is asked for that one value ("What is the medicine strength written on
   it?").
2. The candidates are the value as read, the uncorrected reading, the drug-list match, the other recogniser's
   reading, the reviewer suggestions, and the model's own answer. The model's answer joins only when it is
   close to what was read, is the same kind of value (number or text), and is not just the reading plus
   neighbouring words or a copied label ("Date:", "Mr.", "Tab.").
3. Each candidate is scored as the model's complete answer, including the end of the answer, with spacing
   made uniform ("10mg" is scored as "10 mg"). The scores become probabilities over the candidates.
4. The verdict:
   - **agrees**: the current value wins with at least 90%. Soft doubts are settled and the field can pass.
     Soft doubts are low line confidence, the two recognisers disagreeing, a flagged word on the line, or the
     line being marked for checking. Hard reasons still send it to review: line not found, a drug-list match,
     an auto-corrected spelling, a validation issue, or a dose read far from its medicine.
   - **disagrees**: another candidate wins with at least 80%. The field goes to review with that candidate
     first among the alternatives, **even if every other check passed**. If the model's own answer matches
     the current value, a contrary ranking counts as unsure instead.
   - **unsure**: otherwise. The routing is unchanged.

Without `HTR_AI_CORRECT` the field keeps `value`. `confirmed_value` is always set only by a person. The result is on the field as
`ai_check` (`model`, `verdict`, `answer`, `candidates` with probabilities, and `settled` for any doubts it
cleared). `review_summary.ai_field_check` counts the verdicts. The studio's Fields tab shows the verdict and
the top readings, and marks the AI's preferred reading among the Confirm chips.

**Model:** by default the largest Qwen3-VL Instruct already downloaded that fits the GPU next to the OCR
models (8B needs 11.5 GB or more, 4B needs 6 GB, then 2B; Apache-2.0), so an 8 GB card uses the 4B. On an 8 GB
card the 8B overflowed on dense pages: Windows spilled it into system memory and pages took hours.
`HTR_VLM_MODEL` overrides it. Models over 3B load in 4-bit (`HTR_VLM_QUANT`). On 6B and larger the output
layer is quantised too and the token-embedding table stays in system RAM (`HTR_VLM_EMBED_CPU`). The same
loaded model serves AI word suggestions (`HTR_AI_SUGGESTIONS=1`), so the GPU never holds two copies. Nothing
leaves the machine.

Measured on an RTX 5050 Laptop GPU (8 GB) with the OCR models loaded:

| Model | GPU memory, model | Peak with OCR models | Time per prescription |
| :--- | ---: | ---: | ---: |
| Qwen3-VL-2B, bf16 | 4.3 GB | 7.3 GB | about 10 s |
| Qwen3-VL-4B, 4-bit | 2.7 GB | about 5.5 GB | about 9 s |
| Qwen3-VL-8B, 4-bit, embeddings in RAM | 4.2 GB | 7.0 GB per page; 8.1 GB once while loading; spills on dense pages with word review | about 9 s |

Another program using the GPU (a game launcher overlay, Steam, a browser with hardware acceleration) can
stall a run on an 8 GB card. Close them before long runs.

### Correct, then flag (`HTR_AI_CORRECT=1`)

The desktop app turns this on by default, together with AI word review (`HTR_AI_SUGGESTIONS=1`). Set
either variable to `0` before starting the app to turn it off. The API server on its own keeps both off.

- **Jumbled words in the text** (`app/ai/ocr/ai_word_review.py`): when the model's re-reading of an unsure
  line passes the word-suggestion checks (two looks agree, close to what was read, drug names only from the
  list or the other reader), a jumbled word is replaced in the text. A word counts as jumbled when it is not
  a known word or the review had already flagged it. Each change becomes a flag of kind `ai_corrected` with
  the reason 'Local AI corrected "X" to "Y" (...). Is this correct?' and the original word as the one-click
  undo. It is also recorded in the block's `corrections` (by `ai`), so the field built from that line shows
  the as-read value, goes to review, and the AI field check cannot settle it.
- **What it will not change:** a known word that was not flagged (that stays a suggestion), any number
  (dose, age, date), and any word where the handwriting model prefers the current reading. The AI also
  re-reads lines one at a time, crops are scaled to at most 0.8 megapixels, and the step is skipped when less
  than 1 GB of GPU memory is free, so it cannot overfill the card.
- **Critical fields:** on a "disagrees" verdict the model's reading becomes `value`, but only for a name
  (patient, doctor), or for a text field where another source (the other recogniser, the drug list, the
  review) has the same reading. A number (dose, age, date) never changes; the AI's reading becomes its first
  suggestion. See `FieldRanker.may_correct` and the results in BENCHMARK.md. The as-read value is
  kept in `ai_check.original` and first among the alternatives, and the field always goes to review with
  'Local AI corrected "X" to "Y" (p%). Is this correct?'.
- `review_summary.ai_corrected` counts the corrected words; the page text, facts and formatted reading are
  rebuilt from the corrected lines.
- **Studio:** the Review tab labels the word "AI corrected" with "Yes, keep" and "No, undo: X". The Fields
  tab shows "AI corrected to" next to the reading on the page, with "Yes: Y" or "No, use X" to confirm.

### Page verdict (`reliability`)

| Key | Meaning |
| :--- | :--- |
| `status` | `ready`: every critical field passed its checks and nothing was left unread. `review_required`: a critical field needs review, or lines were left unread. `low_quality`: most of the text was read with low confidence. |
| `summary` | One line for the reviewer, such as "7 of 9 critical fields passed checks; 1 line(s) could not be read" |
| `ocr_confidence` | The old mean block confidence, which is a reading score and not a correctness probability |
| `critical_fields`, `critical_fields_to_review`, `critical_fields_passed` | Field checks |
| `unread_lines`, `lines_with_flags`, `flagged_words`, `lowest_line_confidence` | Recognition doubts |

`ready` does not mean verified. It means no automated check failed.

## Studio

- **Fields tab:** each field shows the value read on the page, the suggested value, the reasons it needs
  checking, the line cut out of the page and its source text. Confirm the reading, the suggestion or another
  reading, or type the correct value.
- **Page check:** the result summary shows the page check next to OCR confidence. The JSON export and share
  links include `reliability` and the fields with the reviewer's confirmed values.

## Measuring it

### Routing on labelled prescriptions

```powershell
python scripts/evaluate_evidence.py
```

This reads the 21 gold pages with labelled fields and scores each predicted field against the gold value.

- `silent_error_rate`: wrong fields that passed every check, divided by all wrong fields. The target is 0.
- `auto_pass_accuracy`: the share of fields that passed checks and are correct.
- `review_load`: the share of fields sent to a reviewer.
- `suggestion_hit`: wrong fields whose suggestion or alternatives hold the right value.

Results on the 21 labelled prescriptions (234 scored fields, 10 of them wrong):

| Routing | Wrong fields that passed silently | Share of passed fields that are right | Fields sent to review |
| :--- | ---: | ---: | ---: |
| Line confidence only | 7 of 10 | 96.9% | 5.1% |
| + the losing reading, unfiltered | 4 of 10 | 97.4% | 35.0% |
| + noise filters (drug list, impossible values, whole-token match) | 4 of 10 | 98.0% | 13.3% |
| + second read of single-reader lines (shipped) | **2 of 10** | **99.0%** | **14.1%** |

The second read caught "70 mg" printed-reader misreads of "10 mg" at 97–98% line confidence and offers
"10 mg" as the alternative. Two errors still pass. "John Doc" for "John Doe" was read the same way by both
recognisers. "Elena Perova" for "Elena Petrova" met a second reading too garbled to compare. Both are names,
which no list can check. 22 gold fields were not extracted at all; this layer cannot flag a field that was
never found.

Outputs are cached, so thresholds can be re-tuned without the GPU:
`python scripts/evaluate_evidence.py --cached --critical-conf 0.85`.

### With the local AI field check

```powershell
python scripts/evaluate_evidence.py --cached --rank Qwen/Qwen3-VL-8B-Instruct
```

Same 21 prescriptions, 234 fields, 10 of them wrong:

| Routing | Wrong fields that passed silently | Share of passed fields that are right | Fields sent to review |
| :--- | ---: | ---: | ---: |
| Evidence checks only | 2 of 10 | 99.0% | 14.1% |
| + AI field check, Qwen3-VL-2B | **0 of 10** | **100%** | 7.3% |
| + AI field check, Qwen3-VL-8B (4-bit) | **0 of 10** | **100%** | **6.8%** |

The model preferred "John Doe" and "Elena Petrova", the two names that passed before. It also preferred
"10 mg" where the printed reader had "70 mg", "42" for the age read as "12", and the right spelling of three
more names ("Wei Li" twice, "Maria Garcia"). For "Aisha Xhan" it preferred "Aiska Khan": still wrong, but it
sent the field to a person. Every wrong field now goes to review, and review load is about half what it was,
because the model settles doubts it can see are unfounded.

The 8B raised one false alarm. "Sachin Sansare" is handwriting ambiguous between S and B, and the model
preferred "Sachin Bansal", a common surname that is not what is written. This is why its preferred reading
is only ever a suggestion for the reviewer. The 2B raised two false alarms.

Rankings are cached per model (`outputs/evidence_eval/cache/rank_<model>`), so `--agree-p` and `--disagree-p`
can be re-tuned without the GPU. These are 21 pages, 20 of them synthetic: the thresholds need re-checking on
real hospital pages before anyone relies on them.

### Gold regression gate

```powershell
python scripts/evaluate_gold.py --label current
```

```powershell
python scripts/check_regression.py current
```

The second command compares the run with `datasets/gold_baseline.json`. It fails when any page's line CER
rises by more than 0.03 or its word / field F1 falls by more than 0.03. It also fails when a group's average
line CER rises by more than 0.005 or its field F1 falls by more than 0.005. Use `--update` to accept a run as
the new baseline.
