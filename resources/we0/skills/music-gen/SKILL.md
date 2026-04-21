---
name: music-gen
description: "Generate original songs with lyrics and vocals. Use when users ask to sing, create a song, make music, compose, or generate audio. Supports style prompts, custom lyrics, duration control, and instrumental mode."
allowed-tools:
  - Bash
---

# Music Generation Skill

Generate original songs using **Google Gemini Lyria 3**. Supports short clips, longer songs, custom lyrics, and instrumental output.

## When to Use

- User says "sing me a song", "make a song", "create music"
- User provides lyrics and asks for a song
- User describes a music style they want to hear
- User says "generate a song about..."

## Command

```bash
we0 sing generate "style description" [--model clip|pro|<model-id>] [--lyrics "lyrics text"] [--duration 60] [--instrumental]
```

The command prints the saved MP3 path to stdout.

- In Telegram/IM chats, include that absolute `.mp3` path in your reply so current-chat delivery auto-sends the song as audio.
- If you intentionally want a separate explicit send, use `we0 send audio /path/to/song.mp3 "optional caption"`.

### Parameters

| Flag | Default | Description |
|------|---------|-------------|
| `"style description"` | required | Music style prompt (e.g. `"dreamy lo-fi chill hop, soft female vocal, warm piano"`) |
| `--model ...` | auto | `clip`, `pro`, or a full Gemini model id such as `lyria-3-pro-preview` |
| `--lyrics "..."` | empty | Optional lyrics with section tags like `[verse]`, `[chorus]`, `[bridge]` |
| `--duration N` | 60 | Requested duration in seconds (service clamps to `10-180`; clip is always 30s) |
| `--instrumental` | false | Generate without vocals |

### Output

Prints the saved MP3 file path to stdout. Explicit send example:
```bash
we0 send audio /path/to/song.mp3 "optional caption"
```

If you are already replying inside the current Telegram chat, prefer current-chat auto-delivery by including the absolute `.mp3` path in your reply text.

## Examples

### Simple song
```bash
we0 sing generate "upbeat pop rock, energetic drums, bright chorus"
```

### Song with custom lyrics
```bash
we0 sing generate "dreamy city-pop, airy female vocal, shimmering synths" --model pro --lyrics "[Verse]\nMidnight glow on my screen\nCoffee steam like a dream\n\n[Chorus]\nLet the music carry me\nThrough the night so peacefully"
```

### Instrumental track
```bash
we0 sing generate "epic orchestral cinematic, strings and brass" --model pro --duration 120 --instrumental
```

### Short jingle
```bash
we0 sing generate "cute happy ukulele jingle" --model clip
```

## Style Prompt Tips

- Include **genre** or blend (pop, city-pop, jazz, lo-fi, orchestral, EDM...)
- Include **instruments** (piano, guitar, drums, strings, synth, brass...)
- Include **mood / energy** (dreamy, energetic, melancholic, cute, cinematic...)
- Include **language** if you want vocals in a specific language
- Example: `"melancholic acoustic folk, gentle Japanese vocal, fingerpicked guitar, autumn evening vibe"`

## Lyrics Format

Use structure tags for song sections:
```
[Verse]
First verse lyrics here
Line two of verse

[Chorus]
Chorus lyrics here
Repeated refrain

[Bridge]
Bridge section
Something different

[Outro]
Ending lyrics
```

## Model Guidance

- `clip` maps to `lyria-3-clip-preview` and always produces a 30-second clip
- `pro` maps to `lyria-3-pro-preview` and is better for songs with longer structure or supplied lyrics
- If no model is specified, short no-lyrics requests prefer `clip`; longer or lyric-driven requests prefer `pro`

## Technical Notes

- Backend: official Gemini API via `google-genai`
- Models: `lyria-3-clip-preview`, `lyria-3-pro-preview`
- Output can include audio plus model-produced lyric/structure text; audio bytes are saved as MP3
- Audio format: MP3
- Output saved to `~/.we0claw/profiles/<profile>/music/`

## Troubleshooting

If generation fails:
1. Check provider config: the `gemini` provider must be enabled with a valid API key
2. Run `we0 sing models` and confirm at least one Lyria model is listed
3. If the request is short and you want faster turnaround, force `--model clip`
4. If Gemini returns auth/quota errors, verify the API key and account quota first

## IM Delivery Pattern

Typical IM flow:
1. Run `we0 sing generate ...`
2. Get back an absolute MP3 path
3. In the same reply, write a short natural line and include the absolute MP3 path on its own line so the song is attached back to the current chat automatically

Example:
```text
写了一小段，发你听。
/Users/you/.we0claw/profiles/main/music/song-20260407-060520-a2da3f9c.mp3
```
