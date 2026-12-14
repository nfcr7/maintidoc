# Task 8.1: proposed training route, NOT run

> **Task 8.1b update (2026-12-11).** Use the **pilot-v2** files in `finetuning/pilot/build_v2/sft/` wherever this plan says `finetuning/pilot/build/sft/`. Version 1 is kept only for traceability, because its system prompt no longer matches production.
> - Longest v2 prompt: 2,554 tokens. Longest v2 target: 573 tokens. P15 totals 3,127 tokens, so `max_length` is raised from 3072 to **4096** (the production context): 3072 would truncate its target JSON.
> - Remaining decisions 4 (prompt wording) and 5 (two-column extraction) are resolved in code; see `task_8_1b_report.md`. Decision 1 (permission to use the manuals) is **still unresolved**: no upload.
> - The data is labelled **PILOT**: a training smoke test, not evidence of quality improvement.

> **Current dataset: pilot-v3** (`finetuning/pilot/build_v3/sft/`). It is v2 with two source lists completed in M02 (train); validation and test are unchanged.

> **Task 8.2 update (2026-12-11).** The plan is implemented in `finetuning/kaggle/train_pilot.ipynb` (see its `README.md`), still **not run**. Three choices differ from the text below: gradient accumulation is **4**, not 8 (15 updates instead of 9); precision is **float32**, not fp16 (fp16 loss scaling can skip updates); the test file is in the package, but it is only hashed until the guarded final cell.

**Scope:** the pilot only checks the pipeline end to end on Kaggle: data loading, masking, training, merge and Ollama import. 18 training examples cannot demonstrate a quality gain.

**Nothing has been run:** nothing was installed or downloaded on this laptop, and nothing has been uploaded.

## Route: Hugging Face Transformers + PEFT LoRA + TRL `SFTTrainer`
1. **Base checkpoint.** `Qwen/Qwen3-1.7B`, Apache 2.0, the BF16 Hugging Face weights. This is the checkpoint audited as the source of `qwen3:1.7b` (see `audit/MODEL_AUDIT.md`).
   - Pin the exact HF commit in the notebook and record it.
   - The model card requires `transformers>=4.51` (`KeyError: 'qwen3'` below that).
2. **Data.** Use `finetuning/pilot/build/sft/train.jsonl` for training and `validation.jsonl` for evaluation loss.
   - Do **not** upload or open `test.jsonl` during training; it is kept for the final comparison.
   - Render the text yourself with the Qwen3 template, `enable_thinking=False`, and the production Ollama prompt (` /no_think` appended to the user turn):
     - `prompt` = template(system + user, `add_generation_prompt=True`), ending in `<think>\n\n</think>\n\n`;
     - `completion` = target JSON + `<|im_end|>`.
   - This gives a *prompt–completion* dataset; TRL trains only on the completion by default (`completion_only_loss`). It avoids relying on `assistant_only_loss`, which needs `{% generation %}` tags in the chat template.
3. **LoRA, proposed starting values.**
   - Adapter: r = 16, alpha = 32, dropout 0.05, targets `q_proj k_proj v_proj o_proj gate_proj up_proj down_proj`.
   - Optimiser: learning rate 1e-4 (the TRL docs' suggestion for adapters), 3 epochs, batch 1 × gradient accumulation 8.
   - Sequence and memory: `max_length` 4096 (longest v2 example: 3,127 tokens, prompt + target), gradient checkpointing.
   - Precision: fp16 if the GPU is a T4 or P100, which lack bf16; bf16 otherwise.
   - Choose epochs and checkpoints on **validation** loss only.
4. **Evaluation after training, in Ollama.**
   - Run the 7 frozen test examples through the same prompt, the same `format=` schema and `temperature 0`, for both the base `qwen3:1.7b` and the fine-tuned model.
   - Score with `generation.validate` and a human comparison with the targets.
   - The SAN regression cases (`eval/task_6_1`) stay as they are.
   - Seven examples cannot support a statistically meaningful claim.
5. **Export to Ollama.**
   - Merge the adapter: `PeftModel.from_pretrained(base, adapter)` then `model = model.merge_and_unload()`. Note that this is not in-place. Then `save_pretrained`, with the tokenizer.
   - Convert with llama.cpp: `convert_hf_to_gguf.py <merged> --outtype f16`, then `llama-quantize … Q4_K_M`, the same quantization as the current model.
     - **Check first** that the llama.cpp version used lists Qwen3 (`--print-supported-models`). The scripts exist, but their Qwen3 support was not confirmed from the docs.
     - The Ollama docs say GGUF files are imported without quantization, so quantize before importing.
   - Write a `Modelfile` with `FROM ./model-q4_k_m.gguf`, plus the `TEMPLATE`, `PARAMETER stop` and other defaults copied from `ollama show qwen3:1.7b --modelfile`, so the thinking and `/no_think` behaviour is identical. Then run `ollama create maintidoc-qwen3-1.7b-ft -f Modelfile`.
     - Ollama also documents `FROM <safetensors dir>`, but its supported-architecture list was not confirmed for Qwen3. GGUF is the safer route.
   - **Production stays unchanged:** `generation.DEFAULT_MODEL` remains `qwen3:1.7b` until a separate, explicit decision.

## Remaining decisions (yours)
1. **Permitted use of the sources.** Both manuals restrict reproduction without written authorization: Leroy-Somer p. 3 and KSB p. 2. The training files contain verbatim excerpts, so uploading them to Kaggle (a third party) needs explicit permission, from your professor and/or the manufacturers. Training on Kaggle is **blocked** until you decide this.
2. **Kaggle GPU and quota.** The official notebooks page is JavaScript-rendered and could not be read, so the accelerator type (often T4 ×2 or P100), weekly quota and session limit are **unconfirmed**. Check them in the notebook's settings before choosing fp16/bf16 and the batch size.
3. **Dataset size and authorship.** The 29 pilot examples were written and reviewed by Claude only. Before final training, they need an independent human review (for example by you or the professor) and many more examples.
4. **System prompt wording.** The production prompt says "matériel fictif" (fictional equipment) and refers to the SAN manual context. The training data uses the prompt **unchanged**, so training matches production. Whether to adapt it for real manuals is a separate production decision, outside 8.1.
5. **Production ingestion of the motor manual.** Two-column interleaving in `extract_pdf` would degrade retrieval. Fixing it is a production change for a later task.
6. **Kaggle internet access.** It is needed to download `Qwen/Qwen3-1.7B` (about 4 GB) and to `pip install` the libraries inside Kaggle, not on this laptop.
