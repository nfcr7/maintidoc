# Experimental Ollama model `maintidoc-qwen3-pilot`

**Not run yet:** it needs the Q4_K_M file from the Kaggle export (`finetuning/kaggle/README_eval_export.md`).

- **Separate model:** the default `qwen3:1.7b` is not replaced, and the import script checks that its digest is unchanged.
- **MaintiDoc default:** `generation.DEFAULT_MODEL` stays `qwen3:1.7b`. The pilot is used only when you type its name in the "Modèle Ollama" field, with provider `ollama`.
- **Prompt format:** the Modelfile copies the TEMPLATE and PARAMETERs of the installed `qwen3:1.7b` (saved copy: `qwen3_1.7b_template.txt`, SHA-256 `ae370d88…`). With `think=false`, MaintiDoc then sends the same ` /no_think` prompt with an empty `<think></think>` block that was used in training.
- **Token counting and citations:** production code is reused unchanged. `generation.TOKENIZERS` maps the pilot name to the same Qwen3 tokenizer. JSON schema, `validate` and citation checks are the same as for `qwen3:1.7b`.
- **Disk:** Ollama copies the 1.1 GB file into its own store, so 2.2 GB is needed while both copies exist. Keep the downloaded file until the checks pass.

## Commands (PowerShell, in `C:\Users\hp\mantidoc_youssef`, Ollama running)
```powershell
# 1. Put the 3 Kaggle files in finetuning\runs\pilot_01_export\, then check them (creates nothing):
.venv\Scripts\python finetuning\ollama\import_pilot_model.py --check
# 2. Import, verify, and ask one validation question (P11) with MaintiDoc's settings:
.venv\Scripts\python finetuning\ollama\import_pilot_model.py --smoke
# 3. Use it in MaintiDoc: Streamlit > provider "ollama" > Modèle Ollama: maintidoc-qwen3-pilot
# To remove it later (qwen3:1.7b is not affected):
ollama rm maintidoc-qwen3-pilot
```
The Docker backend reaches the host's Ollama at `http://host.docker.internal:11434`, so no container change is needed.

**Do not** compare its answers with the `float32` Kaggle answers to judge fine-tuning: quantization, Ollama's JSON schema and the runtime all differ. A fair comparison runs `qwen3:1.7b` and `maintidoc-qwen3-pilot` through the same MaintiDoc questions.
