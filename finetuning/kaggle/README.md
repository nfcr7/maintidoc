# Running the MaintiDoc pilot on Kaggle

> **Stop: permission first.** The dataset contains excerpts from the Leroy-Somer and KSB manuals. Both manuals forbid reproduction without written authorization. **Do not upload anything until this is settled** with your professor and/or the manufacturers. A private Kaggle dataset is still an upload to a third party.
>
> The reference answers also still need an independent human review (`finetuning/pilot/review_examples.md`).

**What this is:** a technical pilot with 18 training examples. It shows whether the pipeline works. It cannot prove that answers improve.

## The two files you need
| File | Use |
|---|---|
| `finetuning/kaggle/train_pilot.ipynb` | the notebook, imported into Kaggle |
| `finetuning/kaggle/dist/maintidoc_pilot_v3_kaggle.zip` | the private dataset (data, hashes, support code, pinned versions) |

Kaggle's menus change from time to time, so a label below may differ slightly.

## 1. Create the private dataset
1. On Kaggle: **Create > New Dataset**.
2. Drop in `maintidoc_pilot_v3_kaggle.zip`. Title: for example `maintidoc-pilot-v3`.
3. Check that visibility is **Private**, then create it. Kaggle normally unpacks the ZIP; the notebook handles both cases.

## 2. Import the notebook
1. **Create > New Notebook**, then **File > Import Notebook** and choose `train_pilot.ipynb`.
2. Keep the notebook **Private**: its outputs show manual excerpts.
3. **Add Input** > your private dataset.
4. In the settings panel:
   - **Accelerator: GPU T4 x2**. Only one GPU is used. Avoid the P100: recent `torch` builds do not support it.
   - **Internet: On**, needed for the libraries and about 4 GB of model weights. Kaggle may ask you to verify your phone number.
   - No Hugging Face token or other secret is needed.

## 3. Smoke test (do this first)
1. Leave section 1 as it is: `RUN_SMOKE = True`, `RUN_FULL = False`, `RUN_FINAL_TEST = False`.
2. Choose **Run All**.
3. Check that:
   - section 4 shows the GPU, its memory and the versions;
   - section 7's checks, printed in section 9, include `Labels OK` and `Loss OK`;
   - section 9 shows 2 updates, finite losses, `392/392` adapter tensors changed and the peak GPU memory.

## 4. Full pilot (same session)
Continue in the **same session**, right after a successful smoke test. Do **not** run section 1 again: it must come before `torch` is imported, so it would stop with an error.
1. Add a new code cell just above section 10 containing only:
   ```python
   RUN_FULL = True
   ```
2. Run that cell, then the code cells of sections **10** (training), **11** (comparison) and **13** (results ZIP). Leave section 12 alone.
3. Expect **15 optimizer updates** (18 examples, effective batch 4, 3 epochs). I could not measure the duration here; `run_record.json` will contain it.
4. Keep the browser tab open, and download the results before you stop the session: files of an interactive session can be lost when it ends.

## 5. Download and review
1. In the **Output** section of the side panel (`/kaggle/working`), download `maintidoc_pilot_results.zip`. Run section 13 again first if you ran anything after it.
2. Contents:
   - `full/adapter/` and `full/tokenizer/`: the LoRA adapter (not the base model) and the tokenizer;
   - `full/run_record.json`: base revision, settings, dataset hashes, losses, update count, runtime, versions;
   - `base_validation.json`: base answers saved before training;
   - `comparison/validation_comparison.md` (to read) and `.csv` (to fill in);
   - `smoke/` if the smoke test ran, and `pip_freeze.txt`.
3. In the CSV, fill in the four `human_…` columns for each answer:
   - **factual support:** does the cited evidence really say this?
   - **completeness:** is a condition, warning or step missing?
   - **clarification/abstention:** was asking, refusing or answering the right choice?

Automatic checks cover only JSON, structure and citation IDs. A valid ID does not prove that the claim is true.

## 6. Final test (once, at the very end)
Do this only when you have reviewed validation and will not change the data, prompts or settings any more.
1. Upload the unzipped results folder as another **private** dataset and add it to the notebook.
2. In a **new session**, before running anything, edit section 1: set `RUN_SMOKE = False`, `RUN_FULL = False`, `RUN_FINAL_TEST = True`, and set `ADAPTER_OVERRIDE` to the folder that contains `adapter/` and `run_record.json`. Use the Input panel's copy-path button; the path ends in `/full`.
3. Run all, then download the results again. The seven answers are in `final_test/`.

The notebook refuses to start the test twice in one session. It cannot know about other sessions, so keeping it to one run is up to you.

## If something fails
| Message | What to do |
|---|---|
| `No GPU` / `does not work with torch` | Accelerator: GPU T4 x2, then restart the session |
| `Expected one pilot package … found 0` | Add the private dataset to the notebook |
| `found 2` | Remove the duplicate dataset or old version |
| `Hash mismatch` / `File altered` | Upload the original ZIP again; do not edit its files |
| `Restart the session: these settings must come before torch` | You ran section 1 a second time. To start the full pilot, do not restart: follow step 4. Otherwise restart the session and run from the first cell |
| The session ended before the full pilot | Start a new session and repeat step 3, then step 4 |
| pip cannot resolve the versions | Kaggle's image has changed: send me the message rather than removing the pins |
| `CUDA out of memory` | Restart so that nothing else uses the GPU. If it happens again, stop and send me the output; do not lower `MAX_LENGTH` |
| `updates done` / `Bad losses` | Training did not run properly: do not use that adapter |

## What comes later
Merging the adapter, converting it to GGUF Q4_K_M, and comparing it with the current Ollama model are the next task. Do not compare these `float32` answers with Ollama's Q4 answers: the differences would mix quantization and fine-tuning.
