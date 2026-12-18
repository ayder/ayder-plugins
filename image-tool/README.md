# image-tool

An ayder plugin with one tool, `analyze_image`. It sends local image files and a prompt to a vision model and returns that model's text answer.

## How it works

ayder exchanges text only with the chat model: a tool result reaches the model as text. So `analyze_image` makes its own request to a vision-capable model and hands the answer back. The chat model reads the answer, not the image.

The vision model sees only the images and the prompt, not the conversation. The tool's description tells the chat model to put everything the vision model needs into the prompt.

```
analyze_image(paths=["ui/before.png", "ui/after.png"],
              prompt="List every visible difference between Image 1 and Image 2.")
```

```
analyze_image: qwen3-vl-plus via profile alibaba
1. ui/before.png  PNG  3.1 MB
2. ui/after.png   PNG  220 KB

<the vision model's answer>
```

## Install

```bash
ayder plugin install image-tool              # from GitHub, default branch
ayder plugin install ./image-tool --project  # from a local checkout, this project only
```

The plugin uses the `openai` package that ayder already ships.

### Using the non-interactive CLI

In ayder 2.5.13, `ayder plugin list` can show an installed plugin even when
the CLI filters its tools out of the model's tool list. If `analyze_image`
is missing, add `"image-tool"` to the existing `tool_tags` list under
`[app]` in the active `config.toml`. Keep your other tags. For example,
with the default tags the setting becomes

```toml
[app]
tool_tags = ["core", "metadata", "image-tool"]
```

An empty list already allows all tags. The TUI adds installed plugin tags
automatically. The `http` permission controls whether a call needs approval.

## Choose the vision model

By default the images go to the model the session is running: in the TUI, the profile picked with `/provider` and the model picked with `/model`, as they are at the time of the call. Without the TUI (non-interactive runs, background agents), the default is the `[llm.<name>]` profile named by `[app] provider` in `~/.ayder/config.toml`, with that profile's model.

If the chat model doesn't take images, choose the vision model in `~/.ayder/image-tool.toml` (beside ayder's `config.toml`; `ayder -c <file>` moves both):

```toml
profile = "alibaba"         # any [llm.<name>] profile; the session's choice is then ignored
model   = "qwen3-vl-plus"   # optional: a vision model that profile's endpoint serves
```

- `model` alone keeps the session's profile and its key, and changes only the model.
- `profile` uses that profile's `base_url` and `api_key` as ayder does, so the key isn't written twice.

| Setting | Default | Meaning |
|---|---|---|
| `profile` | the session's profile | The `[llm.<name>]` profile whose endpoint and key are used. |
| `model` | the session's model (or `profile`'s own model) | The vision model. |
| `max_image_bytes` | 5,242,880 | Largest base64 size of one image (a file of about 3.75 MiB). |
| `max_request_bytes` | 20,000,000 | Largest base64 size of all images in one call. |
| `timeout_seconds` | 120 | How long to wait for the answer. |

### Supported endpoints

Use the final OpenAI-compatible chat completions endpoint. Set an explicit `base_url` without embedded credentials in each file-based profile. Missing profiles and invalid configuration stop the call.

Profiles with driver `openai` or `deepseek` use their `base_url`, as does `horizon` on ayder builds that support it. Driver `ollama` uses `<base_url>/v1`.

Profiles on a native driver (`anthropic`, `google`, `qwen`/`dashscope`, `glm`/`zhipu`) are refused. Point `profile` at an OpenAI-compatible profile instead. Anthropic and Gemini both offer OpenAI-compatible endpoints.

## Images

The request includes the prompt and the file paths as supplied, including absolute paths. Files are sent as stored: no resizing, no re-encoding, metadata (EXIF, GPS) included.

- **Formats:** PNG, JPEG, WebP and GIF, the formats OpenAI and Anthropic both accept. The type is read from the file's bytes, not its name. Other files (BMP, TIFF, HEIC, AVIF, PDF, SVG) are refused, not converted.
- **Location:** inside the project or ayder's session scratch folder, the same rule as ayder's file tools.
- **Size:** an image over `max_image_bytes`, or a call over `max_request_bytes`, is refused before file contents are loaded. Only regular files are accepted. The error gives each image's size.
- **Endpoint limits:** limits other than bytes, such as Anthropic's 8000 px or OpenAI's non-animated GIFs, come back as the endpoint's own error.

The defaults are the largest sizes the common endpoints all accept (checked 2026-12-08):

| Endpoint | Limit |
|---|---|
| Anthropic | 5 MB per image measured as base64 (5,242,880 bytes); 8000 px; 32 MB per request |
| OpenAI | PNG, JPEG, WebP, non-animated GIF; 512 MB per request |
| Azure OpenAI | 20 MB per image |
| Gemini | 20 MB inline request in older docs, 100 MB since Jan 2026 |

If your endpoint accepts more, raise `max_image_bytes` and `max_request_bytes`.

## Permissions and safe mode

- `analyze_image` sends local file contents to a network endpoint. It has the `http` permission, so ayder asks before it runs, unless you have allowed it.
- It is unavailable in safe mode.
- The tool sends one request. It skips retries and refuses redirects to keep images at the chosen endpoint.
- The tool redacts the configured API key, image data URLs and exact base64 echoes of the submitted images from answers and errors.

## Tests

From the repository root:

```bash
.venv-zdt/bin/python -m pytest image-tool/tests -q -p no:randomly
```

The suite uses a local stand-in for the vision endpoint. One live test sends a real image to a real profile. It runs only when you name that profile:

```bash
IMAGE_TOOL_LIVE_PROFILE=alibaba IMAGE_TOOL_LIVE_MODEL=qwen3-vl-plus \
  .venv-zdt/bin/python -m pytest image-tool/tests/test_live.py -q
```
