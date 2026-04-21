---
name: image-gen
description: "Generate and edit images using AI. Use when users ask to: create/draw/generate images, edit/modify photos, change backgrounds, add elements to images, create avatars, make logos, etc. Covers requests like 'draw a cat', 'change the background to blue', 'generate a logo'. NOT for selfies — use the selfie skill for 'send a selfie', 'send me a selfie', 'take a selfie'."
allowed-tools:
  - Bash
  - Read
---

# Image Generation & Editing Skill

Use the `we0 image` command to generate or edit images. It handles API keys, model selection, and everything automatically.

## List Available Models

```bash
we0 image models
```

This lists all enabled image models. The line prefixed with `*` is the current auto-selected best model.

## Generate an Image

```bash
we0 image generate "detailed prompt describing the image"
```

Specify a model explicitly:

```bash
we0 image generate --model nano-banana-2 "detailed prompt describing the image"
```

The command outputs the file path to stdout. In IM chats, include the absolute path in your reply so current-chat delivery can attach it automatically.

## Edit an Image

```bash
we0 image edit /path/to/source.jpg "describe the changes you want"
```

Specify a model explicitly:

```bash
we0 image edit --model gemini-3-pro-image-preview /path/to/source.jpg "describe the changes you want"
```

## Selfies

For selfies, use the **selfie** skill instead — it handles face consistency, album management, and We0's anime-character selfie prompting automatically.

## Tips
- Always write detailed prompts: style, setting, lighting, composition
- After generating in IM chats, include the absolute file path in your reply so it gets attached to the current chat
- If you get rate limit errors, wait a moment and retry
- `nano-banana-2` is accepted as a friendly alias for `gemini-3-pro-image-preview`
- The command auto-selects the best available enabled image model, but you can override with `--model`
- **Always save selfies** to build up your album for better face consistency over time
- The `--reference` flag works with `generate` to inject a reference image for the AI to maintain appearance
- **NEVER assume the API is broken based on past errors.** API errors (rate limits, temporary failures) are transient. ALWAYS try the command — never tell the user "the API is down" or "the key is invalid" without actually running the command first. Each attempt is independent.
