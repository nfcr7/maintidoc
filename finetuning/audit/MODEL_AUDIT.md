# Task 8.1: model and tokenizer audit

**Method.** Ollama 0.40.19 metadata was read through `/api/show`. That endpoint reads the manifest and the GGUF header only; no model was loaded and `/api/ps` was empty. The raw output is in `ollama_show_qwen3_1.7b.json`; the verbose token list was used for the comparison below and not kept. Official pages were checked on 2026-12-10.

## Configured production model
| Item | Value | Evidence |
|---|---|---|
| Ollama tag used by MaintiDoc | `qwen3:1.7b` | `generation.DEFAULT_MODEL` |
| Digest | `8f68893c685c3ddff2aa3fffce2aa60a30bb2da65ca488b61fff134a4d1730e7` | `/api/tags`; ollama.com/library/qwen3:1.7b shows `8f68893c685c · 1.4GB` |
| Weights blob | `sha256-3d0b790534fe…` (1,359,293,444 bytes) | Modelfile `FROM` |
| Format and quantization | GGUF, **Q4_K_M** (`general.file_type` 15) | `details`, `model_info` |
| Architecture | `qwen3`: 28 blocks, hidden 2048, FFN 6144, 16 attention heads and 8 KV heads, head dim 128, RoPE base 1e6 | `model_info` |
| Parameters | 2,031,739,904 (`size_label` 1.7B) | `model_info` |
| Context | GGUF `context_length` 40960; MaintiDoc uses `num_ctx` **4096** | `model_info`; `generation.DEFAULT_NUM_CTX` |
| Capabilities | completion, tools, thinking | `/api/show` |
| Default parameters | temperature 0.6, top_k 20, top_p 0.95; stops `<|im_start|>` and `<|im_end|>` | Modelfile (MaintiDoc overrides temperature to 0) |
| License | Apache 2.0 | license blob; HF model card |

A second local model, `qwen3.5:2b` (Q8_0), is present but **not** configured. It is out of scope.

## Matching Hugging Face checkpoint: `Qwen/Qwen3-1.7B`
- **Architecture:** HF `config.json` for Qwen3-1.7B has hidden_size 2048, intermediate_size 6144, 28 layers, 16 attention heads, 8 KV heads, head_dim 128, max_position_embeddings 40960, vocab_size 151936 and tie_word_embeddings true. Every field matches the GGUF metadata above.
- **Size:** GGUF `size_label` 1.7B and `basename` Qwen3; the 2.03 B parameter count includes the tied embeddings.
- **Tokenizer:** identical to the Qwen3 tokenizer family (next section).
- **Limit of the evidence:** the Ollama library page does **not** name the HF repository. The mapping is therefore a strong inference from matching metadata, not a published statement. Ollama's weights are a Q4_K_M quantization; their exact conversion source and revision are not published. The same mapping was used in the earlier reports.

**Context limit:** the HF model card gives a native context of 32,768 tokens, while the GGUF metadata says 40960. Production uses 4096, which is far below either, so this does not matter here.

## Tokenizer compatibility (`Qwen/Qwen3-0.6B` used in production for counting)
Production counts prompt tokens with `TOKENIZERS = {'qwen3:': 'Qwen/Qwen3-0.6B'}` from the local HF cache. I checked it against the GGUF's embedded tokenizer:

| Check | Result |
|---|---|
| Real tokens (IDs 0–151668) | **151,669 / 151,669 identical**, 0 mismatches |
| Extra GGUF entries | 267 `[PAD151669]`… placeholders padding the vocabulary to 151,936, which equals `vocab_size` |
| BPE merges | **151,387 = 151,387, identical lists** |
| Pre-tokenizer | GGUF `qwen2`, matching HF `Qwen2Tokenizer` |
| EOS / pad | `<|im_end|>` = 151645 and `<|endoftext|>` = 151643 in both |
| HF `tokenizer_config.json` (0.6B vs 1.7B, official pages) | The added tokens, chat template, eos/pad and tokenizer class shown appear identical. The fetched pages differed by 4 characters; that difference was not resolved. |

**Conclusion:** the Qwen3-0.6B tokenizer files are compatible with `qwen3:1.7b` for counting and for training-data tokenization. Nothing needs to change in production.

## Chat template and thinking mode
- **Production setting:** `call_ollama(..., think=False)`. The Ollama template then appends **` /no_think`** to the last user message and starts the assistant turn with `<think>\n\n</think>\n\n`.
- **HF template** with `enable_thinking=False`, tested locally on a pilot example:
  - it renders the prompt ending `<|im_start|>assistant\n<think>\n\n</think>\n\n`;
  - it renders the full conversation as **prompt + JSON + `<|im_end|>`**, so the prompt is an exact prefix of the full text and suits a completion-only loss;
  - it does **not** add ` /no_think`.
- **Difference:** ` /no_think` only, about 4 tokens, already covered by `TEMPLATE_MARGIN = 64`.
  - **Recommendation for training:** append ` /no_think` to the user turn when rendering training text, so training matches the Ollama inference prompt exactly.
- **Thinking mode:** off in production. With `enable_thinking=True` the HF template does not add an empty think block, so do **not** train in thinking mode.
- **Output format:** Ollama receives a JSON schema through `format=`. That constrains decoding, but the training targets already conform to the same schema (`generation.output_schema`).
