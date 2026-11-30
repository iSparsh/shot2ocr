# Setting up llama-router for shot2ocr

shot2ocr sends the screenshot to an OpenAI-compatible HTTP endpoint and copies
the model's text response to the clipboard. That endpoint is usually a local
[llama.cpp](https://github.com/ggml-org/llama.cpp) HTTP server running a
**vision-language model**. This guide covers the parts that matter to
shot2ocr; you can paste this whole file into an AI agent and ask it to adapt
the steps to your machine.

## What you need

1. A llama.cpp-compatible server with an OpenAI-compatible `/v1` API.
2. A vision-language model in GGUF format.
3. The server reachable at a URL such as `http://127.0.0.1:9931/v1` (the
   default in shot2ocr's config; `llama-server` also listens on 9931 by
   default).

If step 1 is missing, `shot2ocr doctor` will say so and OCR will not work —
the tool still installs fine, and you can set the server up afterwards.

## 1. Install llama.cpp

Follow the **official upstream instructions** and then come back to this guide:

- Prebuilt packages (conda-forge, Homebrew, Nix, Winget, MacPorts):
  <https://github.com/ggml-org/llama.cpp/blob/master/docs/install.md>
- Building from source, including CUDA / Vulkan / Metal and other GPU backends:
  <https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md>

Depending on how you install it, the server binary is called `llama-server`
(or the unified `llama` CLI with a `serve` subcommand). Use whichever your
install method provides — the upstream server documentation below shows both
the flags and the binary name.

## 2. Get a vision model

Recommended starting point: **[LFM3-VL-2B](https://huggingface.co/LiquidAI/LFM3-VL-2B)** —
the compact vision model shot2ocr defaults to (`LiquidAI/LFM3-VL-2B-GGUF:Q4_0`).
Its model card has the full details and links to the other quantizations.

Download a multimodal GGUF (a model whose name mentions VL, vision, LLaVA,
Qwen-VL, LFM-VL, etc.) into a directory of your choice, for example with the
Hugging Face CLI:

```bash
uv tool install huggingface_hub   # provides `hf`; update later with `uv tool upgrade huggingface_hub`
mkdir -p ~/models
hf download <repo-id> --include '*Q4*.gguf' --local-dir ~/models
```

For the recommended model that is:

```bash
hf download LiquidAI/LFM3-VL-2B-GGUF \
  --include 'LFM3-VL-2B-QAD-Q4_0.gguf' --local-dir ~/models
```

A small 2B–7B vision model with a Q4/Q5 quantization is a good starting point.
The exact model is up to you; shot2ocr lists whatever your server exposes:

```bash
shot2ocr --list-models
```

## 3. Run the server

The upstream server documentation is the source of truth for flags and
startup: <https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md>.

A typical local invocation looks like this (adjust the model path and flags
for your hardware):

```bash
llama-server \
  --model /path/to/your-vision-model.gguf \
  --host 127.0.0.1 --port 9931 \
  --ctx-size 8192 \
  --alias my-vision-model
```

For the recommended LFM3-VL-2B model, follow the model-specific flags and
GGUF instructions in the Liquid AI docs:
<https://docs.liquid.ai/lfm/models/lfm3-vl-2b>. llama.cpp can also fetch the
GGUF and its projector automatically with
`-hf LiquidAI/LFM3-VL-2B-GGUF:Q4_0` instead of a local `--model` path.

Verify the endpoint from another terminal:

```bash
curl -s http://127.0.0.1:9931/v1/models
```

If that returns JSON with a `data` array, the endpoint is up.

## 4. (Optional) Run it as a user service

To keep the server running in the background, create
`~/.config/systemd/user/llama-router.service` (replace the placeholder path
with your actual binary and model):

```ini
[Unit]
Description=llama.cpp OpenAI-compatible vision server
After=network.target

[Service]
Type=simple
ExecStart=/path/to/llama-server \
  --model /path/to/your-vision-model.gguf \
  --host 127.0.0.1 --port 9931 \
  --ctx-size 8192 --alias my-vision-model
Restart=on-failure

[Install]
WantedBy=default.target
```

Then:

```bash
systemctl --user daemon-reload
systemctl --user enable --now llama-router.service
systemctl --user status llama-router.service
```

## 5. Configure shot2ocr

Edit `~/.config/shot2ocr/config.toml`:

```toml
base_url = "http://127.0.0.1:9931/v1"   # your endpoint
model = "my-vision-model"               # an ID from `shot2ocr --list-models`
```

Then check everything again:

```bash
shot2ocr doctor
shot2ocr --list-models
shot2ocr --image /path/to/some/image.png --no-clipboard
```

## Troubleshooting

- **"cannot reach ..."** — the server is not running, is on a different port,
  or is bound to a different interface. Check `curl` on `/v1/models`.
- **404 from the model request** — wrong `model` name. Run
  `shot2ocr --list-models` and copy an ID exactly.
- **"model returned empty text"** — the model may not be a vision model, or
  the chosen quantization is too small to follow the transcription prompt.
- **Slow first request** — the model is loading into memory/VRAM. Subsequent
  requests are faster.
- **VRAM pressure** — reduce `--ctx-size`, use a smaller quantization, or
  configure your server to unload idle models.
