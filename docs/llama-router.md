# Setting up llama-router for shot2ocr

shot2ocr sends the screenshot to an OpenAI-compatible HTTP endpoint and copies
the model's text response to the clipboard. That endpoint is usually a local
[llama.cpp](https://github.com/ggml-org/llama.cpp) server (or a router in front
of one) running a **vision-language model**. This guide explains what that is
and how to get one running. You can paste this whole file into an AI agent and
ask it to adapt the steps to your machine.

## What you need

1. A llama.cpp-compatible server with an OpenAI-compatible `/v1` API.
2. A vision-language model in GGUF format (a VL / multimodal model).
3. The server reachable at a URL such as `http://127.0.0.1:9931/v1` (the
   default in shot2ocr's config).

If step 1 is missing, `shot2ocr doctor` will say so and OCR will not work —
the tool still installs fine, and you can set the server up afterwards.

## 1. Install llama.cpp

Pick the method for your distro:

```bash
# Arch / CachyOS
sudo pacman -S llama.cpp

# Debian / Ubuntu
sudo apt install llama.cpp

# Fedora
sudo dnf install llama.cpp

# macOS (Homebrew)
brew install llama.cpp

# Or build from source
git clone https://github.com/ggml-org/llama.cpp
cmake -B llama.cpp/build -DGGML_CUDA=ON   # omit CUDA flags on CPU-only machines
cmake --build llama.cpp/build --config Release -j
```

Confirm the binary exists: `command -v llama-server || command -v llama`.

## 2. Get a vision model

Download a multimodal GGUF (a model whose name mentions VL, vision, LLaVA,
Qwen-VL, LFM-VL, etc.) into a directory of your choice, for example:

```bash
mkdir -p ~/models
# Using the Hugging Face CLI (pip install -U huggingface_hub)
hf download <repo-id> --include '*Q4*.gguf' --local-dir ~/models
```

A small 2B–7B vision model with a Q4/Q5 quantization is a good starting point.
The exact model is up to you; shot2ocr lists whatever your server exposes:

```bash
shot2ocr --list-models
```

## 3. Run the server

Start a server bound to localhost with an OpenAI-compatible API. Adapt the
port, model filename, and context size to your machine:

```bash
llama-server \
  --model ~/models/<your-vision-model>.gguf \
  --host 127.0.0.1 --port 9931 \
  --ctx-size 8192 \
  --alias my-vision-model
```

Verify it from another terminal:

```bash
curl -s http://127.0.0.1:9931/v1/models
```

If that returns JSON with a `data` array, the endpoint is up.

## 4. (Optional) Run it as a user service

To keep the server running in the background, create
`~/.config/systemd/user/llama-router.service` (adjust paths and flags):

```ini
[Unit]
Description=llama.cpp OpenAI-compatible vision server
After=network.target

[Service]
Type=simple
ExecStart=%h/.local/bin/llama-server \
  --model %h/models/<your-vision-model>.gguf \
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
- **VRAM pressure** — reduce `--ctx-size`, use a smaller quantization, or configure
  your server to unload idle models.
