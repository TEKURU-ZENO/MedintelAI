# OCR / HTR Benchmark

**Author:** Dev Mehta  
**Date:** 2026-11-24  
**Engine:** hybrid PP-OCRv6 + fine-tuned medical TrOCR, with line following, reader fusion and context spelling correction  
**Hardware:** NVIDIA RTX 5050 Laptop GPU (8 GB)  
**Run:** `backend/scripts/evaluate_gold.py --label baseline` (results in `outputs/gold_eval/baseline.json`; re-run on 2026-12-17 with the same accuracy)

## Summary

The run covers 71 gold pages in six groups. An earlier engine is shown for comparison. Lower is better for error rates; higher is better for F1 and reading order.

| Group | Pages | Line CER | Word error (WER) | Word F1 | Page CER | Reading order | Field F1 | Seconds / page | Line CER, earlier engine |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Printed pages | 8 | **0.5%** | 4.0% | 0.971 | 0.4% | 1.000 | n/a | 5.4 | 0.5% |
| Synthetic prescriptions | 20 | **6.2%** | 9.4% | 0.897 | 9.1% | 1.000 | 0.932 | 7.9 | 7.6% |
| Sample pages (notes, prescription) | 3 | **20.3%** | 34.7% | 0.812 | 12.7% | 1.000 | 0.750 | 24.2 | 21.3% |
| Sample cursive notes | 5 | **13.6%** | 29.4% | 0.815 | 11.5% | 0.961 | n/a | 36.0 | 16.9% |
| GNHK handwriting | 20 | **21.5%** | 40.6% | 0.714 | 35.7% | 0.998 | n/a | 19.0 | 22.4% |
| FUNSD scanned forms | 15 | **63.8%** | 72.8% | 0.809 | 27.5% | 0.853 | n/a | 18.7 | 64.2% |

## Local AI correction (correct, then flag)

The same 71 pages, read again with the local vision-language model reviewing unsure lines and correcting
jumbled words (`HTR_AI_SUGGESTIONS=1 HTR_AI_CORRECT=1`, model Qwen3-VL-4B in 4-bit, run on 2026-12-17,
results in `outputs/gold_eval/ai_correct.json`). Each corrected word stays flagged "Is this correct?" with
the original one click away. Numbers (doses, ages, dates) are never changed.

| Group | Line CER without AI | Line CER with AI | Word error without | Word error with | Seconds / page without | with |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| Printed pages | 0.5% | 0.5% | 4.0% | 4.0% | 4.3 | 4.8 |
| Synthetic prescriptions | 6.2% | **6.2%** | 9.4% | **9.1%** | 5.6 | 8.6 |
| Sample pages (notes, prescription) | 20.3% | **20.1%** | 34.7% | **34.4%** | 20.9 | 37.3 |
| Sample cursive notes | 13.6% | **13.5%** | 29.4% | **29.3%** | 29.3 | 86.9 |
| GNHK handwriting | 21.5% | **21.0%** | 40.6% | **39.7%** | 14.2 | 23.2 |
| FUNSD scanned forms | 63.8% | **63.6%** | 72.8% | **72.7%** | 14.2 | 45.4 |

Field F1 on the labelled prescriptions is unchanged (0.932 synthetic, 0.750 sample).

**What it changed:** 40 words on 30 pages were corrected in the text; 55 more proposals stayed suggestions.
Checked against the gold text, 29 corrections are right ("Universiry" → "University", "Signafure" →
"Signature", "Rogsi" → "Rossi", "Maiding" → "Mailing"), 2 are wrong ("regression" → "suggestion" on a cursive
note, "Prescribed" → "Presented" on a prescription; both swap one real word for another on a flagged word),
and 9 cannot be judged from the gold words alone. No drug name or dose was changed.

**Critical fields with the AI check** (21 labelled prescriptions, 234 fields, 10 read wrong):

| Setup | Wrong fields that passed unflagged | Passed fields that are right | Fields sent to review | Wrong fields |
| :--- | ---: | ---: | ---: | ---: |
| No AI check | 2 of 10 | 99.0% | 14.1% | 10 |
| AI check, flag only (4B) | 0 of 10 | 100% | 9.0% | 10 |
| AI check, correct then flag (4B) | 0 | 100% | 9.0% | 6 |

In correct-then-flag mode the AI fixed 5 wrong fields ("John Doc" → "John Doe", "Elena Perova" → "Elena
Petrova", "Wei Jo" → "Wei Li" twice, "Maria Jereia" → "Maria Garcia"), changed 1 right name to a wrong one
("Sachin Sansare" → "Sachin Bansal") and 1 wrong name to another wrong one. Doses and ages it disputes
("70mg" read for "10mg", age "12" for "42") stay as read with the AI's reading as the first suggestion: an
earlier rule that let it change numbers turned a right age 61 into 67, and letting it spell drug names
produced "Losartan" → "Losaran". The 8B model (4.2 GB) gives the same field results with a lower review load
(6.8%) but does not fit next to the OCR models on an 8 GB GPU: on dense pages the overflow spilled into
system memory and the run stalled, so 8 GB cards use the 4B.

## Best sample page

**`cursive_ml_lifecycle`**: every one of its 22 lines was extracted, with no missed lines and no extra text. It scored line CER 1.1%, word error 4.2%, word F1 0.975 and reading order 1.000.

## Metrics

- **Line CER**: character edit distance between each gold line and its matched output line, plus every character of gold lines with no match, divided by all gold characters.
- **Word error (WER)**: the same at word level. Punctuation counts, so "data." against "data" is an error.
- **Word F1**: bag-of-words overlap with punctuation removed. It ignores order and line breaks.
- **Page CER**: character edit distance over the whole page text, so order and line breaks count.
- **Reading order**: Kendall tau of matched lines (1.0 means the gold order).
- **Field F1**: facts extracted from prescriptions (drug, strength, frequency, duration, timing, patient fields), only for pages labelled with fields.
- **Missed** / **Extra**: gold lines with no output match, and output lines with no gold match.

Each group's figure is the mean of its pages.

## Test sets

| Group | What it is |
| :--- | :--- |
| Printed pages | Clean printed and typed documents |
| Synthetic prescriptions | Generated handwritten-style prescriptions with labelled medicines |
| Sample pages | Real phone photos supplied for this project: two notebook pages and a dental prescription |
| Sample cursive notes | Real handwritten study notes supplied for this project (transcribed by hand, writer's spelling kept) |
| GNHK handwriting | Public GNHK handwritten pages (gold covers part of each page, so extra text is overstated) |
| FUNSD scanned forms | Public FUNSD noisy scanned forms with tables and fields |

## Printed pages

| Page | Line CER | WER | Word F1 | Page CER | Order | Field F1 | Lines | Missed | Extra | Seconds |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| printed_consent_forms | 0.0% | 0.0% | 1.000 | 0.0% | 1.000 | n/a | 6 | 0 | 0 | 5.1 |
| printed_lab_reports | 0.0% | 0.0% | 1.000 | 0.0% | 1.000 | n/a | 7 | 0 | 0 | 7.2 |
| printed_mixed_documents | 0.0% | 0.0% | 1.000 | 0.0% | 1.000 | n/a | 6 | 0 | 0 | 4.9 |
| printed_referral_forms | 0.0% | 0.0% | 1.000 | 0.0% | 1.000 | n/a | 6 | 0 | 0 | 5.3 |
| printed_discharge_summaries | 0.4% | 5.9% | 0.955 | 0.4% | 1.000 | n/a | 6 | 0 | 0 | 5.0 |
| printed_admission_forms | 0.4% | 3.1% | 0.969 | 0.4% | 1.000 | n/a | 6 | 0 | 0 | 6.0 |
| printed_clinical_notes | 1.1% | 7.1% | 0.976 | 1.1% | 1.000 | n/a | 6 | 0 | 0 | 5.1 |
| printed_prescriptions | 1.8% | 16.3% | 0.864 | 1.7% | 1.000 | n/a | 7 | 0 | 0 | 4.7 |

## Synthetic prescriptions

| Page | Line CER | WER | Word F1 | Page CER | Order | Field F1 | Lines | Missed | Extra | Seconds |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| rxsynth_prescription_00429 | 0.0% | 0.0% | 0.961 | 6.5% | 1.000 | 1.000 | 9 | 0 | 1 | 8.6 |
| rxsynth_prescription_00095 | 0.4% | 2.2% | 0.941 | 5.5% | 1.000 | 1.000 | 10 | 0 | 1 | 9.2 |
| rxsynth_prescription_00270 | 0.5% | 2.6% | 0.931 | 7.2% | 1.000 | 0.917 | 9 | 0 | 1 | 7.2 |
| rxsynth_prescription_00986 | 1.1% | 3.2% | 0.918 | 8.8% | 1.000 | 1.000 | 8 | 0 | 1 | 7.7 |
| rxsynth_prescription_00367 | 2.4% | 6.8% | 0.916 | 7.4% | 1.000 | 1.000 | 10 | 0 | 1 | 9.0 |
| rxsynth_prescription_00387 | 2.7% | 4.2% | 0.957 | 2.6% | 1.000 | 1.000 | 7 | 0 | 0 | 7.0 |
| rxsynth_prescription_00370 | 3.4% | 12.5% | 0.889 | 9.2% | 1.000 | 0.824 | 8 | 0 | 1 | 7.0 |
| rxsynth_prescription_00616 | 3.6% | 8.8% | 0.895 | 9.9% | 1.000 | 1.000 | 8 | 0 | 1 | 7.5 |
| rxsynth_prescription_00363 | 5.0% | 12.5% | 0.875 | 10.6% | 1.000 | 0.889 | 8 | 0 | 1 | 7.1 |
| rxsynth_prescription_00828 | 6.2% | 9.3% | 0.889 | 8.0% | 1.000 | 0.933 | 10 | 1 | 1 | 9.8 |
| rxsynth_prescription_00104 | 6.3% | 4.9% | 0.937 | 8.2% | 1.000 | 1.000 | 9 | 1 | 1 | 8.1 |
| rxsynth_prescription_00913 | 6.5% | 13.6% | 0.868 | 7.5% | 1.000 | 0.897 | 10 | 1 | 1 | 8.1 |
| rxsynth_prescription_00990 | 6.7% | 9.1% | 0.923 | 8.0% | 1.000 | 0.889 | 8 | 1 | 1 | 6.6 |
| rxsynth_prescription_00906 | 7.2% | 7.9% | 0.904 | 7.4% | 1.000 | 0.870 | 9 | 1 | 1 | 8.4 |
| rxsynth_prescription_00643 | 7.8% | 8.0% | 0.902 | 9.5% | 1.000 | 1.000 | 7 | 1 | 1 | 7.0 |
| rxsynth_prescription_00081 | 8.3% | 11.9% | 0.886 | 9.2% | 1.000 | 0.966 | 10 | 1 | 1 | 8.4 |
| rxsynth_prescription_00825 | 8.3% | 10.9% | 0.874 | 9.2% | 1.000 | 0.966 | 10 | 1 | 1 | 9.4 |
| rxsynth_prescription_00650 | 10.1% | 12.8% | 0.868 | 10.7% | 1.000 | 0.917 | 9 | 1 | 1 | 8.2 |
| rxsynth_prescription_00781 | 11.8% | 16.0% | 0.824 | 13.3% | 1.000 | 0.909 | 7 | 1 | 1 | 6.8 |
| rxsynth_prescription_00432 | 26.5% | 30.0% | 0.778 | 22.6% | 1.000 | 0.667 | 8 | 2 | 1 | 6.6 |

## Sample pages (notes, prescription)

| Page | Line CER | WER | Word F1 | Page CER | Order | Field F1 | Lines | Missed | Extra | Seconds |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| notes_scan_disk | 2.6% | 9.4% | 0.920 | 2.5% | 1.000 | n/a | 7 | 0 | 0 | 16.9 |
| notes_machine_learning | 3.2% | 6.9% | 0.956 | 3.3% | 1.000 | n/a | 22 | 2 | 0 | 13.9 |
| rx_white_tusk | 55.0% | 87.8% | 0.559 | 32.1% | 1.000 | 0.750 | 20 | 10 | 3 | 41.9 |

## Sample cursive notes

| Page | Line CER | WER | Word F1 | Page CER | Order | Field F1 | Lines | Missed | Extra | Seconds |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **cursive_ml_lifecycle** (best) | 1.1% | 4.2% | 0.975 | 1.1% | 1.000 | n/a | 22 | 0 | 0 | 24.4 |
| cursive_linear_regression | 1.3% | 10.1% | 0.973 | 2.3% | 0.840 | n/a | 25 | 0 | 0 | 28.3 |
| cursive_svm_kernels | 11.6% | 40.9% | 0.793 | 9.1% | 1.000 | n/a | 35 | 8 | 4 | 29.5 |
| cursive_unit1_lda | 25.4% | 47.2% | 0.621 | 18.5% | 1.000 | n/a | 25 | 3 | 3 | 69.5 |
| cursive_ml_intro | 28.8% | 44.6% | 0.713 | 26.4% | 0.967 | n/a | 32 | 7 | 5 | 28.1 |

## GNHK handwriting

| Page | Line CER | WER | Word F1 | Page CER | Order | Field F1 | Lines | Missed | Extra | Seconds |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| gnhk_eng_AS_056 | 0.7% | 9.5% | 0.927 | 0.7% | 1.000 | n/a | 4 | 0 | 0 | 12.9 |
| gnhk_eng_EU_109 | 4.6% | 18.8% | 0.896 | 4.1% | 1.000 | n/a | 12 | 0 | 0 | 14.5 |
| gnhk_eng_AF_022 | 5.7% | 22.8% | 0.875 | 5.5% | 1.000 | n/a | 8 | 0 | 0 | 14.6 |
| gnhk_eng_NA_052 | 6.7% | 27.7% | 0.767 | 7.1% | 1.000 | n/a | 10 | 0 | 1 | 18.1 |
| gnhk_eng_AF_113 | 8.5% | 59.1% | 0.444 | 8.0% | 1.000 | n/a | 8 | 0 | 0 | 12.9 |
| gnhk_eng_EU_200 | 9.4% | 29.4% | 0.778 | 22.6% | 1.000 | n/a | 8 | 0 | 1 | 17.3 |
| gnhk_eng_AF_085 | 10.0% | 33.3% | 0.759 | 11.8% | 1.000 | n/a | 7 | 0 | 1 | 14.3 |
| gnhk_eng_EU_059 | 11.5% | 18.8% | 0.903 | 11.0% | 1.000 | n/a | 5 | 0 | 0 | 12.0 |
| gnhk_eng_EU_310 | 15.8% | 57.1% | 0.633 | 9.8% | 1.000 | n/a | 11 | 1 | 0 | 14.1 |
| gnhk_eng_EU_283 | 17.6% | 41.2% | 0.703 | 16.5% | 1.000 | n/a | 7 | 0 | 0 | 8.5 |
| gnhk_eng_AS_041 | 18.4% | 30.3% | 0.803 | 21.3% | 0.980 | n/a | 27 | 2 | 2 | 36.8 |
| gnhk_eng_AF_036 | 20.2% | 38.6% | 0.713 | 19.7% | 1.000 | n/a | 22 | 3 | 2 | 20.0 |
| gnhk_eng_NA_088 | 21.8% | 37.7% | 0.715 | 54.7% | 1.000 | n/a | 19 | 8 | 6 | 23.4 |
| gnhk_eng_AF_046 | 24.0% | 43.6% | 0.487 | 146.1% | 1.000 | n/a | 9 | 2 | 10 | 25.7 |
| gnhk_eng_NA_137 | 25.2% | 61.1% | 0.312 | 204.5% | 1.000 | n/a | 5 | 1 | 10 | 31.1 |
| gnhk_eng_EU_164 | 29.1% | 41.5% | 0.877 | 9.7% | 1.000 | n/a | 13 | 5 | 1 | 19.7 |
| gnhk_eng_AF_031 | 34.6% | 36.2% | 0.903 | 2.4% | 1.000 | n/a | 7 | 2 | 1 | 12.7 |
| gnhk_eng_AF_041 | 40.0% | 44.4% | 0.812 | 16.5% | 1.000 | n/a | 17 | 6 | 3 | 21.4 |
| gnhk_eng_AS_042 | 46.0% | 65.5% | 0.623 | 33.6% | 0.974 | n/a | 25 | 12 | 5 | 22.0 |
| gnhk_eng_NA_012 | 81.0% | 95.5% | 0.355 | 107.5% | 1.000 | n/a | 10 | 7 | 7 | 28.7 |

## FUNSD scanned forms

| Page | Line CER | WER | Word F1 | Page CER | Order | Field F1 | Lines | Missed | Extra | Seconds |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| funsd_87086073 | 45.9% | 55.4% | 0.889 | 42.9% | 0.964 | n/a | 25 | 14 | 7 | 11.4 |
| funsd_82253245_3247 | 47.5% | 59.0% | 0.853 | 16.3% | 1.000 | n/a | 70 | 48 | 14 | 19.8 |
| funsd_87332450 | 47.7% | 55.0% | 0.878 | 28.1% | 0.988 | n/a | 48 | 29 | 12 | 13.5 |
| funsd_87428306 | 57.0% | 61.5% | 0.816 | 12.0% | 0.900 | n/a | 33 | 17 | 12 | 20.5 |
| funsd_82252956_2958 | 59.1% | 68.1% | 0.973 | 28.5% | 0.970 | n/a | 42 | 30 | 8 | 12.0 |
| funsd_86075409_5410 | 60.2% | 81.6% | 0.705 | 31.0% | 1.000 | n/a | 43 | 25 | 8 | 29.5 |
| funsd_82837252 | 64.9% | 77.7% | 0.888 | 45.1% | 0.615 | n/a | 24 | 11 | 12 | 11.5 |
| funsd_82253362_3364 | 65.7% | 79.8% | 0.795 | 23.4% | 0.818 | n/a | 105 | 78 | 20 | 24.2 |
| funsd_83996357 | 67.6% | 77.5% | 0.760 | 29.0% | 0.983 | n/a | 42 | 26 | 11 | 10.6 |
| funsd_93106788 | 67.6% | 71.4% | 0.901 | 24.6% | 0.618 | n/a | 47 | 30 | 23 | 25.2 |
| funsd_85240939 | 70.9% | 77.3% | 0.853 | 15.9% | 1.000 | n/a | 24 | 13 | 13 | 13.8 |
| funsd_87528380 | 71.9% | 77.6% | 0.889 | 25.0% | 1.000 | n/a | 104 | 87 | 26 | 41.4 |
| funsd_85629964 | 73.1% | 78.7% | 0.614 | 6.4% | 1.000 | n/a | 38 | 29 | 12 | 11.0 |
| funsd_83594639 | 77.2% | 81.6% | 0.786 | 36.9% | 0.429 | n/a | 21 | 14 | 13 | 13.5 |
| funsd_83823750 | 80.8% | 89.6% | 0.544 | 46.7% | 0.515 | n/a | 33 | 21 | 12 | 22.7 |

## Known limits

- The sample cursive pages were transcribed by hand for this benchmark, so their scores depend on that reading.
- GNHK gold transcriptions cover only part of each page, so extra-text and page CER figures are higher than the true error.
- `funsd_87086073` prints a signature as text in this run.
- A safety rule that leaves all-capitals words unchanged was added after this run. It was checked on four pages, where results matched or improved.
- The main tables were run with the local AI off. Its effect is in "Local AI correction" above.
- 20 of the 21 pages with labelled fields are synthetic; the AI thresholds need checking on real hospital pages.
