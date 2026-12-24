---
name: tiktok-product-video
metadata:
  video_skill:
    title: TK 英文实拍带货视频（自然流量 + 广告版 · 时长自适应）
    mode: tiktok_real_product
    triggers:
      - tiktok-product-video
      - tk英文
      - tk 英文
      - tiktok英文
      - tiktok shop
      - 实拍带货
      - 英文带货
    default_config:
      platform: tiktok
      language: en-US
      aspect_ratio: "9:16"
      resolution: "1080p"
      cuts: [organic, ad]
description: Turn real product photos with an optional usage clip into high-converting TikTok Shop vertical sales videos (adaptive-length organic cut + punchy ad cut, duration driven by content and natural pacing) with English voiceover, burned-in captions, brand-colored design frame, and a posting pack. Use when the user supplies product photos/video and a listing description and wants a TK/TikTok带货视频, especially for US-market e-commerce. Real footage only — never AI-generate the product itself.
---

# TikTok Product Video (real-footage sales cut)

## System integration

In the AI Video Skill conversation Agent, select this Skill or ask for a TK English real-product video. Choose a product from the library or upload product photos; optionally attach a real usage video. The Agent drafts both cuts in English from the supplied listing and displays each scene and original asset for review. Reply with changes to revise the plan, or confirm organic/ad/both to render. This route uses English Edge TTS, real source assets and the bundled FFmpeg renderer; it never calls an AI image/video generator. Outputs are previewable in the conversation with covers, 720p previews, posting pack and a scene contact sheet. Automatic checks cover file integrity and timing; orientation and product/headline correspondence require the user's visual review and are not claimed as automatically verified. Prices are omitted from the generated video and posting copy by default.

With photos only, make every scene a still with slow zoom and hard cuts. A single photo may be reused for several scenes with distinct captions. With a usage video, include only footage that fits the scene and shows the stated action. Keep the closing CTA on a photo. See the bundled example configs for rendering syntax, and never copy their brands or specifications into a new product script.

## Inputs needed
- Product photos (flat-lay of full kit, hero product, each accessory, packaging/bag)
- One usage video if available (hands plugging in, swapping attachments, in-use shots)
- Listing copy: title, contents, specs, price + export date, SKU/product ID
- Brand name and accent color (sample it from the product)

## Hard rules (trust + conversion)
1. **Real product only.** Never AI-generate or substitute product imagery. Photos go in whole (contain-fit in a card, never crop off parts of the product).
2. **Fix orientation.** Check every photo: logos upside down → rotate 180°. This is common with bag/packaging shots.
3. **Claims only from the listing.** Explicitly supplied specifications may be quoted; do not invent numbers, scarcity ("before it sells out"), or results.
4. **Price:** do not burn price into video unless confirmed live today. Exported prices go stale; note the export date in the posting pack and tell the user to recheck before posting.
5. **Count consistency:** if the title and enumerated contents disagree, use the title count only and never enumerate counts on screen. Flag the mismatch to the user.
6. **Risky accessories** (e.g. wire brushes that can scratch paint): leave them out of the hero cuts or frame carefully; don't invite damage claims.
7. **Safe zones:** keep headlines above y≈450 and captions above y≈1620 on a 1080×1920 canvas; TikTok UI covers the bottom ~300px and right rail.

## Two cuts, content-driven duration (quality first)
Do **not** force every product into a rigid 37s or 15s runtime. Choose the most effective pacing and duration based on how rich the product features and real assets are (and follow any explicit duration requested by the user):

### A. Organic cut — adaptive ~20–55s (typically 55–145 English words)
Structure: scroll-stopping hook → brand/hero showcase → key usage & real benefits (source footage if available, otherwise photos) → standout details/accessories → storage/everyday value → end card with CTA button "TAP THE PRODUCT LINK".
- Simple single-item products with 2–4 photos: keep it tight (~20–30s) so every cut feels crisp with zero filler.
- Multi-piece kits or feature-rich products: expand naturally (~30–55s) so each real selling point breathes without rushing.

### B. Ad cut — punchy ~10–25s (typically 25–65 English words, TTS speed +8%)
Structure: pain hook in first 2–3s → clearest proof/use scene → top 2–3 benefits → crisp CTA end card.
- Optimize for immediate thumb-stop and conversion clarity; never pad or rush just to hit an arbitrary second count.

## Workflow
1. **Inspect assets.** Contact-sheet all photos (label each), if a usage video is available, extract frames every ~5s to find plug-in / attachment / in-use moments. Note orientation fixes.
2. **Write script** tailored to the product's actual selling points and asset count. One crisp idea per sentence; sentences become scenes.
3. **Voiceover.** Render the English script at natural energetic pacing (never heavily time-stretch the voice). Let the natural spoken duration (+ ~0.6s breathing tail) drive the final video length, then align scene cuts to detected sentence silence midpoints (`silencedetect=noise=-35dB:d=0.18`) so visuals and captions match speech cleanly.
4. **Design frame** (PIL, 1080×1920): soft brand-tinted gradient background + translucent accent circles; pill badge top center `BRAND • N-PIECE KIT`; bold headline (≤3 lines, ~88px); photo in white rounded card (contain-fit, card height fits photo aspect, soft shadow); black caption pill with short benefit line (not full transcript). End card adds accent CTA button.
   Video scenes: same frame with a transparent 960×720 window at (60,520); source clip center-cropped 960×720 from 1280×720, placed under the overlay PNG.
5. **Music.** Synthesized royalty-free bed (script included): 122bpm pop arpeggio C–G–Am–F + soft kick/bass, mixed ~-18dB under voice, fade out last 1.2s. Safe to post as-is; user may overlay a trending TikTok sound at low volume instead.
6. **Assemble** with `scripts/render.py config.json` (see examples/). Key ffmpeg facts:
   - Still scenes: feed ONE frame and let `zoompan` expand it (`d=frames`). Feeding a looped image makes zoompan multiply frames and the first scene eats the whole video — the #1 bug in this pipeline.
   - Slow zoom 1.00→1.07 per still; hard cuts between scenes (TikTok pace), no xfades.
   - `loudnorm=I=-14:TP=-1.5` final; H.264 CRF 20, AAC 160k, faststart.
   - Also export a 720×1280 version for forwarding/preview.
7. **Verify before delivery.** Extract a frame from every scene into a contact sheet and eyeball: right photo per headline, logo readable, captions inside safe zone, real clip visible. Check duration/resolution with ffprobe. State plainly what you could not verify (e.g. TTS brand-name pronunciation — ask user to listen once).
8. **Posting pack** (txt): 3 caption options (benefit / gift / problem-solution angles) with hashtags incl. campaign tag from listing (e.g. #TikTokShopHolidayHaul), one pinned-comment question, voiceover script, posting notes (cover file, attach product link/SKU, recheck price).

## Deliverables
- `Brand-Product-TikTok-EN.mp4` (1080×1920 organic) + `-720p.mp4`
- `Brand-Product-TikTok-EN-15s-Ad.mp4`
- `cover.jpg` (first scene render)
- `posting-pack.txt`
- Report: structure, what was verified by frame check, price/count caveats, one listen-check ask.

## Dependencies
Python 3 + Pillow + numpy, ffmpeg. Any TTS that outputs mp3/wav. No paid APIs, no stock music.
