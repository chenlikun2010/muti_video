#!/usr/bin/env python3
"""Config-driven TikTok product video renderer (see ../SKILL.md).

Usage: python3 render.py config.json
Config fields:
  badge        str   top pill text, e.g. "VIEWSUN  •  17-PIECE KIT"
  accent       [r,g,b] brand color
  bg_top/bg_bottom [r,g,b] gradient (optional, defaults to pink tints)
  voiceover    path  mp3/wav, whole script in one file
  music        path or "synth" (royalty-free bed generated here)
  output       path  final mp4
  cover        path  optional, first still scene saved as jpg
  scenes[]     each: {type:"still", photo, headline, caption, duration, rotate180?, cta?}
                     {type:"video", source, start, headline, caption, duration}
Paths are resolved relative to the config file's directory.
Scene durations should come from voiceover silence detection (SKILL.md step 3).
"""
import json, os, subprocess, sys, wave
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter

W, H = 1080, 1920
FONT_CANDIDATES_B = ["/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
                     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                     "/System/Library/Fonts/Supplemental/Arial Bold.ttf"]
FONT_CANDIDATES_R = ["/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
                     "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                     "/System/Library/Fonts/Supplemental/Arial.ttf"]
def _pick(cands):
    for c in cands:
        if os.path.exists(c): return c
    raise SystemExit("No usable font found; install Noto Sans or edit FONT_CANDIDATES_*")
FONT_B, FONT_R = _pick(FONT_CANDIDATES_B), _pick(FONT_CANDIDATES_R)
def font(size, bold=True): return ImageFont.truetype(FONT_B if bold else FONT_R, size)

class Design:
    def __init__(self, cfg):
        self.badge = cfg["badge"]
        self.accent = tuple(cfg.get("accent", [255, 46, 136]))
        self.top = np.array(cfg.get("bg_top", [255, 243, 248]), float)
        self.bot = np.array(cfg.get("bg_bottom", [255, 205, 226]), float)
        self.dark = (24, 18, 24); self.white = (255, 255, 255)

    def bg(self):
        arr = np.linspace(0, 1, H)[:, None, None] * (self.bot - self.top) + self.top
        im = Image.fromarray(np.repeat(arr, W, axis=1).astype(np.uint8))
        d = ImageDraw.Draw(im, "RGBA"); a = self.accent
        d.ellipse([-260, -300, 420, 380], fill=a + (38,))
        d.ellipse([760, 1500, 1340, 2080], fill=a + (45,))
        d.ellipse([820, -180, 1240, 240], fill=a + (55,))
        return im

    @staticmethod
    def wrap(d, text, fnt, maxw):
        lines, cur = [], ""
        for w in text.split():
            t = (cur + " " + w).strip()
            if d.textlength(t, font=fnt) <= maxw: cur = t
            else: lines.append(cur); cur = w
        if cur: lines.append(cur)
        return lines

    def header(self, d, headline):
        f = font(34); tw = d.textlength(self.badge, font=f)
        d.rounded_rectangle([(W-tw)/2-34, 64, (W+tw)/2+34, 132], 34, fill=self.accent)
        d.text(((W-tw)/2, 78), self.badge, font=f, fill=self.white)
        f2 = font(88); lines = self.wrap(d, headline, f2, 940)
        while len(lines) > 3 and f2.size > 60:
            f2 = font(f2.size-8); lines = self.wrap(d, headline, f2, 940)
        y = 168
        for ln in lines:
            tw = d.textlength(ln, font=f2)
            d.text(((W-tw)/2, y), ln, font=f2, fill=self.dark); y += int(f2.size*1.08)

    def caption(self, d, text, y=1460):
        f = font(46); lines = self.wrap(d, text, f, 880)
        while len(lines) > 2 and f.size > 24:
            f = font(f.size-2); lines = self.wrap(d, text, f, 880)
        if len(lines) > 2:
            raise ValueError("Caption too long for TikTok safe zone")
        h = max(118, len(lines)*60+44)
        d.rounded_rectangle([60, y, W-60, y+h], 36, fill=self.dark + (232,))
        ty = y + (h - len(lines)*60)//2 + 2
        for ln in lines:
            tw = d.textlength(ln, font=f)
            d.text(((W-tw)/2, ty), ln, font=f, fill=self.white); ty += 60

    def still(self, scene, resolve):
        im = self.bg(); d = ImageDraw.Draw(im, "RGBA")
        self.header(d, scene["headline"])
        ph = Image.open(resolve(scene["photo"])).convert("RGB")
        if scene.get("rotate180"): ph = ph.rotate(180)
        available = 800 if scene.get("cta") else 940
        cw = 960; ch = min(available, int(cw*ph.height/ph.width)+24)
        x0, y0 = 60, 450 + (available-ch)//2; x1, y1 = x0+cw, y0+ch
        shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(shadow).rounded_rectangle([x0, y0+14, x1, y1+14], 48, fill=(120, 20, 70, 90))
        im = Image.alpha_composite(im.convert("RGBA"), shadow.filter(ImageFilter.GaussianBlur(18))).convert("RGB")
        card = Image.new("RGB", (cw, ch), self.white)
        ph.thumbnail((cw-24, ch-24), Image.LANCZOS)
        card.paste(ph, ((cw-ph.width)//2, (ch-ph.height)//2))
        mask = Image.new("L", (cw, ch), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, cw, ch], 48, fill=255)
        im.paste(card, (x0, y0), mask)
        d = ImageDraw.Draw(im, "RGBA")
        d.rounded_rectangle([x0, y0, x1, y1], 48, outline=self.white, width=6)
        if scene.get("cta"):
            d.rounded_rectangle([170, 1320, 910, 1430], 55, fill=self.accent)
            f = font(54); t = scene.get("cta_text", "TAP THE PRODUCT LINK")
            tw = d.textlength(t, font=f); d.text(((W-tw)/2, 1348), t, font=f, fill=self.white)
            self.caption(d, scene["caption"])
        else:
            self.caption(d, scene["caption"])
        return im

    def overlay(self, scene):
        im = self.bg().convert("RGBA"); d = ImageDraw.Draw(im, "RGBA")
        self.header(d, scene["headline"])
        px = np.array(im); px[520:1240, 60:1020, 3] = 0; im = Image.fromarray(px)
        d = ImageDraw.Draw(im, "RGBA")
        d.rounded_rectangle([60, 520, 1020, 1240], 40, outline=self.white, width=6)
        self.caption(d, scene["caption"], y=1320)
        return im

def synth_music(path, dur):
    sr = 44100; t = np.arange(int(sr*dur))/sr; music = np.zeros_like(t)
    chords = [[261.63,329.63,392.0],[196.0,246.94,392.0],[220.0,261.63,329.63],[174.61,220.0,349.23]]
    beat = 60/122
    for bar in range(int(dur/(beat*4))+1):
        ch = chords[bar % 4]
        for i in range(8):
            st = bar*beat*4 + i*beat/2
            if st >= dur: break
            f = ch[i % 3] * (2 if i >= 6 else 1)
            seg = np.arange(int(sr*beat/2))/sr
            tone = (np.sin(2*np.pi*f*seg) + 0.35*np.sin(4*np.pi*f*seg)) * np.exp(-seg*7) * 0.16
            a = int(st*sr); music[a:a+len(tone)] += tone[:max(0, len(music)-a)]
        for i in range(4):
            st = bar*beat*4 + i*beat
            if st >= dur: break
            seg = np.arange(int(sr*0.16))/sr; a = int(st*sr)
            kick = np.sin(2*np.pi*(120-70*seg/0.16)*seg) * np.exp(-seg*22) * 0.30
            bass = np.sin(2*np.pi*(ch[0]/2)*seg) * np.exp(-seg*9) * 0.14
            music[a:a+len(kick)] += kick[:max(0, len(music)-a)]
            music[a:a+len(bass)] += bass[:max(0, len(music)-a)]
    fade = min(len(music), int(sr*1.2)); music[-fade:] *= np.linspace(1, 0, fade)
    music = np.clip(music, -0.9, 0.9)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sr)
        wf.writeframes((music*32767).astype("<i2").tobytes())

def main():
    cfg_path = os.path.abspath(sys.argv[1]); base = os.path.dirname(cfg_path)
    cfg = json.load(open(cfg_path))
    resolve = lambda p: p if os.path.isabs(p) else os.path.join(base, p)
    design = Design(cfg); scenes = cfg["scenes"]
    total = sum(s["duration"] for s in scenes)
    work = os.path.join(base, ".render-work-" + Path(cfg_path).stem); os.makedirs(work, exist_ok=True)
    inputs, filters, labels, idx = [], [], [], 0
    for i, s in enumerate(scenes):
        frames = int(round(s["duration"]*30))
        if s["type"] == "still":
            p = os.path.join(work, f"s{i}.png"); design.still(s, resolve).save(p)
            if i == 0 and cfg.get("cover"):
                Image.open(p).save(resolve(cfg["cover"]), quality=92)
            # ONE frame in; zoompan expands it. A looped input multiplies frames.
            inputs += ["-i", p]
            filters.append(f"[{idx}:v]scale=1350:2400,zoompan=z='min(1+0.0011*on,1.07)':"
                           f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s=1080x1920:fps=30,"
                           f"setsar=1,format=yuv420p[v{i}]")
            idx += 1
        elif s["type"] == "video":
            p = os.path.join(work, f"ov{i}.png"); design.overlay(s).save(p)
            inputs += ["-ss", str(s["start"]), "-t", str(s["duration"]), "-i", resolve(s["source"]),
                       "-loop", "1", "-t", str(s["duration"]), "-i", p]
            filters.append(f"[{idx}:v]scale=960:720:force_original_aspect_ratio=increase,crop=960:720,fps=30,"
                           f"pad=1080:1920:60:520:color=pink[base{i}];"
                           f"[base{i}][{idx+1}:v]overlay=0:0,setsar=1,format=yuv420p[v{i}]")
            idx += 2
        labels.append(f"[v{i}]")
    music = cfg.get("music", "synth")
    if music == "synth":
        music = os.path.join(work, "music.wav"); synth_music(music, total + 0.3)
    else:
        music = resolve(music)
    vi, mi = idx, idx + 1
    inputs += ["-i", resolve(cfg["voiceover"]), "-i", music]
    filters.append("".join(labels) + f"concat=n={len(scenes)}:v=1:a=0[vout]")
    filters.append(f"[{vi}:a]adelay=120|120,apad=whole_dur={total}[vo];"
                   f"[{mi}:a]atrim=0:{total},volume=0.18,afade=t=out:st={max(0,total-1.2)}:d=1.2[mu];"
                   f"[vo][mu]amix=inputs=2:duration=first:dropout_transition=0,"
                   f"loudnorm=I=-14:TP=-1.5:LRA=11[aout]")
    out = resolve(cfg["output"])
    cmd = ["ffmpeg", "-y", "-v", "error", "-filter_complex_threads", "1"] + inputs + [
        "-filter_complex", ";".join(filters), "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-threads", "2",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", "-t", str(total), out]
    subprocess.run(cmd, check=True, timeout=600)
    print(f"done {out} ({total:.1f}s)")

if __name__ == "__main__":
    main()
