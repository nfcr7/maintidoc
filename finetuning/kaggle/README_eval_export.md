# pilot_01 on Kaggle: final test and Ollama export

No training. The notebook loads the existing adapter, runs the 7 frozen test examples **once**, then merges, converts to GGUF and quantizes to Q4_K_M.

> **Permission:** both inputs contain or quote manual excerpts. Keep the notebook, both datasets and the outputs **private**.

## Files
| File | Use |
|---|---|
| `finetuning/kaggle/eval_export_pilot.ipynb` | the notebook to import |
| `finetuning/kaggle/dist/maintidoc_pilot_01_adapter.zip` | new private dataset: adapter, run record, recorded validation answers |
| `maintidoc-pilot-v3` (already on Kaggle) | the existing data dataset from `maintidoc_pilot_v3_kaggle.zip`; reuse it, do not upload it again |

## Steps
1. **Upload the adapter:** Kaggle **Create > New Dataset**. Drop `maintidoc_pilot_01_adapter.zip`, title `maintidoc-pilot-01-adapter`, visibility **Private**, then **Create**.
2. **Import the notebook:** **Create > New Notebook > File > Import Notebook** and choose `eval_export_pilot.ipynb`. Keep it **Private**.
3. **Add both inputs:** **Add Input**, then `maintidoc-pilot-v3` and `maintidoc-pilot-01-adapter`.
4. **Settings:** Accelerator **GPU T4 x2**, Internet **On**.
5. **Run:** **Save Version**, then **Save & Run All (Commit)**, then **Save**. Do **not** press Run All in the editor first: that would run the frozen test twice.
6. **Wait:** about 30 to 45 minutes (estimate). Open the version's log to follow it.
7. **Download** from the version's **Output** tab:
   - `maintidoc_eval_results.zip` (small)
   - `maintidoc_eval/export/maintidoc-qwen3-pilot-Q4_K_M.gguf` (about 1.1 GB)
   - `maintidoc_eval/export/SHA256SUMS` and `maintidoc_eval/export/model_metadata.json`
8. **Put the files in place:** move all four into `C:\Users\hp\mantidoc_youssef\finetuning\runs\pilot_01_export\`, then follow `finetuning/ollama/README.md`.

## What the notebook checks
- **Hashes:** every input file is checked. The base weights must match the fingerprint recorded in training.
- **Reproduction:** validation answers are compared with the training session; any difference is recorded.
- **Frozen test:** base and adapter get the same prompts, `float32` and greedy settings. Raw outputs are saved first, then automatic checks, then a blank human review sheet.
- **Merge:** the merged model's validation answers and next-token logits are compared with base + adapter.
- **GGUF:** the metadata is read back: architecture `qwen3`, 28 blocks, Q4_K_M, Qwen tokenizer, `<|im_end|>` end token, and a chat template identical to the base revision.
- **Q4 check:** llama.cpp on CPU runs the validation prompts. This is not the Ollama result.

## If something fails
| Where | What to do |
|---|---|
| Section 2: `missing or altered` | Upload the original ZIP again; do not edit its files |
| Section 4 (tools) | Nothing was tested yet: fix and run a new version. Send me the message |
| Section 8: `not the ones used in training` | Stop: the base download differs. Send me the message |
| **After** section 9 (test done) | Do **not** rerun the test. Download the failed version's log: the raw test outputs are printed between `RAW_OUTPUTS_JSON_START` and `RAW_OUTPUTS_JSON_END`. Then set `RUN_FINAL_TEST = False` in section 1 and run a new version for the export only |
| `CUDA out of memory` | Run a new version; nothing else may use the GPU |
