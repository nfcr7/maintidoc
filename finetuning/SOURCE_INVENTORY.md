# Task 8.1: source inventory and extraction assessment

> **Task 8.1b update (2026-12-11).** The two-column correction now lives in the shared `extraction.extract_pdf` (v3). `pages_columns.jsonl` and the `FOOTERS` cleanup described below belong to pilot version 1 only. Current extraction: `finetuning/extracted_v2/`. Tables are identical in both versions.

**Originals:** `finetuning/manuals_raw/`. The `manulas_raw` spelling does not exist, so `manuals_raw` was used.
- The originals were read only. Their SHA-256 was recomputed before and after extraction, and again by the validator; they are unchanged.
- Derived files are in `finetuning/extracted/` (script `finetuning/scripts/extract_manuals.py`, which reuses `extraction.extract_pdf`).
- Nothing was ingested into Qdrant.

## Inventory
| | LS-4850-FR | KSB-ETANORM-FR |
|---|---|---|
| File | `4850i_fr.pdf` | `Notice-de-service-Etanorm.pdf` |
| Family | industrial electric motors (three-phase asynchronous) | centrifugal pumps (standardised water pump) |
| Manufacturer | Nidec Leroy-Somer (in the text) | KSB SE & Co. KGaA (in the text) |
| Equipment | LS/LSES aluminium, FLS/FLSES cast iron, CILS, PLSES open IP23 motors (frame sizes 56 to 450 in the tables) | Etanorm pump / motor-pump unit (sizes 040-025-200 … 200-150-250 in the general drawings) |
| Document | "Installation et mise en service" | "Notice de service / montage", original instructions |
| Language | French (46 pages detected FR; the other 10 are cover, address page and exploded views or parts lists) | French (84 pages FR; the rest are cover, index, address and 2 blank pages) |
| Revision | `4850 fr - 2026.05 / i` (PDF created 2026-06-08) | `1311.8/06-FR`, © 05/08/2021 (PDF re-saved with iLovePDF on 2025-03-18) |
| Pages | 56 | 90 |
| SHA-256 | `6ae97cfffe5f094ae994ca5d5c582a990f8deb5c72307c5b529b0c57b5004697` | `4bd819c8196ec2463354342ff1b5a1ff94ce9d99f5aed2bfe8181ab9c038c33d` |
| Text | native on 56/56 pages; no OCR needed | native on 88/90 pages; pages 88–89 blank (detected as `blank`, no OCR) |
| Tables (PyMuPDF) | 24, all with a header row | 61, 60 with a header |
| Figures | 9 raster images; vector drawings on 48 pages (exploded views, assembly diagrams) | 2 raster images; vector drawings on 70 pages |
| Copyright | "Ce document est la propriété de Nidec Leroy-Somer. Il ne peut être reproduit… sans notre autorisation" (p. 3) | "Tous droits réservés… ne doivent pas être divulgués, reproduits, modifiés ou communiqués à des tiers sauf autorisation écrite" (p. 2) |

**Duplicates and translations:** none. There are two distinct documents, one per family, both French.

**Suitability:** both manuals are suitable for the pilot, with the exclusions below.

## Extraction assessment (checked against the extracted pages and, where marked, the rendered PDF)
| Problem | Where | Handling |
|---|---|---|
| **Two-column layout interleaved.** `extract_pdf` uses `get_text(sort=True)`, which mixes lines from both columns, so the text is unreadable. | LS-4850-FR, most text pages (e.g. p. 6–10) | Added `pages_columns.jsonl`, which orders PyMuPDF blocks left column then right column, with no character changes. Motor excerpts come from it. **Production ingestion of this manual would hit the same problem.** It is unchanged here, but it needs fixing before ingesting this manual. |
| Margin labels and signal words (DANGER, AVERTISSEMENT, "Avant la mise en service", "Risque de blessures") separated from their paragraph | KSB, single column with a margin | Pump excerpts use the full-width column, or production's sorted text where that is clean. Claims that depended on a lost label were removed (P10). |
| Page footer injected mid-sentence (`1311.8/06-FR`, "NN / 90 Etanorm", "4850 fr - 2026.05 / i") | both manuals | The only cleaning done: these exact patterns are removed (`build_pilot.FOOTERS`). The validator applies the same rule. |
| Units on a separate row (`[L]`, `[g]`, `[Nm]`, `[kW] | [s]`, `Neuf | Maximum`) | KSB P38, P53, P55, P56, P70 | Kept as in production (a separate unit row). Targets cite that row for the unit. |
| Header clipped or footnote digits glued on (`iamètre d'arbre12)`, `etage` for "Filetage", `Remèdes19)`) | KSB P55, P69, P73/P74 | Kept as in production when the meaning is unambiguous (P55). **P69 excluded**: first column clipped, and positions refer to a figure. |
| Merged cells extracted as empty | LS P18 (Incident), KSB P54 (Désignation), P70 (Position) | Only self-contained rows answer questions. No fill-down (it would mean guessing cells). |
| **Merged value cell misread.** Visually, "6" covers materials B and C, but the extraction gives C an empty value. | KSB P47-TAB01 (starts per hour), checked on the **render** | **Excluded.** |
| Two values in one cell ("50 °C 40 °C6)"), where the meaning depends on an ATEX footnote | KSB P46-TAB01, checked on the **render** | Excluded (faithful but ambiguous). |
| Table flattened into one row | LS P09-TAB01 (shaft Ø / minimum distance A) | Excluded. |
| Footnote inserted inside a symbol (`Q 7) Opt`) | KSB P47-TAB02 | Excluded. |
| Figures | both | Not used. The pilot is text-only, and no answer describes a figure. |

**Verified correct on the render:** LS P06-TAB01 (storage duration × grease grade 2/3) matches the extraction. Renders are in `finetuning/audit/renders/`.

**Other tables used in the pilot:** every word of every cell used was checked against the extracted page text.
- **Exact string match:** fails for multi-line cells, because the sorted text wraps them around neighbouring cells.
- **Word level:** every cell matches, with three exceptions:
  - the known `iamètre` header artifact;
  - `10` in LS P19-TAB01, row 132 / M7;
  - `65` in LS P15-TAB01, Acier / M16.
- **The two numbers:** both were then confirmed from the PDF word coordinates.
  - On p. 19, "132", "M7" and "10" are on the same line, y = 453.
  - On p. 15, "65" is on the "Acier" line, y = 491, under the "M16" header, x ≈ 532–545.
  - In the sorted text they were glued to neighbouring text.
- **Render:** `audit/renders/ls4850_p19_check.png`, `ls4850_p15_check.png`.
