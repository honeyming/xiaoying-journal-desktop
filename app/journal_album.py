from __future__ import annotations

import base64
from datetime import date
from html import escape
import hashlib
from io import BytesIO
import os
from pathlib import Path

from PIL import Image, ImageOps

from app.journal_store import JournalStore


MAX_ALBUM_BYTES = 32 * 1024 * 1024
MAX_IMAGES_PER_ENTRY = 1
MAX_EMBEDDED_IMAGE_EDGE = 2400
IGNORED_TAGS = {"旧日记迁移", "日记迁移", "迁移", "导入"}


class JournalAlbumError(RuntimeError):
    pass


class JournalAlbumService:
    def __init__(
        self,
        store: JournalStore,
        journal_root: Path,
        output_dir: Path,
    ) -> None:
        self.store = store
        self.root = Path(journal_root).resolve()
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def create(
        self,
        start_date: str,
        end_date: str,
        title: str = "",
        entry_ids: list[str] | None = None,
    ) -> dict:
        try:
            start = date.fromisoformat(start_date)
            end = date.fromisoformat(end_date)
        except ValueError as exc:
            raise JournalAlbumError("Dates must use YYYY-MM-DD") from exc
        if end < start:
            raise JournalAlbumError("End date must not precede start date")

        entries = [
            entry
            for entry in self.store.list_entries()
            if start.isoformat()
            <= str(entry.get("local_date") or "")
            <= end.isoformat()
            and (self._entry_text(entry) or self._has_image(entry))
        ]
        if not entries:
            raise JournalAlbumError("No text notes in this period")

        selected = self._select_entries(entries, entry_ids)
        tags = self._top_tags(entries)
        album_title = (
            str(title or "").strip()[:80]
            or self._default_title(start, end, tags)
        )
        generated = self._render_html(
            title=album_title,
            start=start,
            end=end,
            entries=selected,
        )
        payload = generated.encode("utf-8")
        if len(payload) > MAX_ALBUM_BYTES:
            raise JournalAlbumError("Album output is too large")

        title_suffix = hashlib.sha256(
            album_title.encode("utf-8")
        ).hexdigest()[:8]
        content_suffix = hashlib.sha256(payload).hexdigest()[:8]
        file_name = (
            f"xiaoying-album-{start.isoformat()}_"
            f"{end.isoformat()}-{title_suffix}-{content_suffix}.html"
        )
        target = self.output_dir / file_name
        revision_prefix = (
            f"xiaoying-album-{start.isoformat()}_"
            f"{end.isoformat()}-{title_suffix}-"
        )
        legacy = self.output_dir / (
            f"xiaoying-album-{start.isoformat()}_"
            f"{end.isoformat()}-{title_suffix}.html"
        )
        if legacy != target:
            legacy.unlink(missing_ok=True)
        for previous in self.output_dir.glob(revision_prefix + "*.html"):
            if previous != target:
                previous.unlink(missing_ok=True)
        temporary = target.with_name(f".{target.name}.tmp")
        with temporary.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        target.with_suffix(".pdf").unlink(missing_ok=True)
        return {
            "file_name": file_name,
            "path": str(target),
            "title": album_title,
            "entry_count": len(entries),
            "highlight_count": len(selected),
        }

    def _select_entries(
        self,
        entries: list[dict],
        entry_ids: list[str] | None,
    ) -> list[dict]:
        wanted = {
            str(entry_id).strip()
            for entry_id in (entry_ids or [])
            if str(entry_id).strip()
        }
        selected = [
            entry
            for entry in entries
            if not wanted or str(entry.get("id")) in wanted
        ]
        if wanted and not selected:
            raise JournalAlbumError("Selected notes were not found")
        unique: dict[str, dict] = {}
        for entry in selected:
            key = str(entry.get("id") or "").strip()
            if not key:
                key = "|".join(
                    (
                        str(entry.get("local_date") or ""),
                        str(entry.get("created_at_utc") or ""),
                        self._entry_text(entry)[:300],
                    )
                )
            unique[key] = entry
        return sorted(
            unique.values(),
            key=lambda entry: str(entry.get("created_at_utc") or ""),
        )

    def _render_html(
        self,
        *,
        title: str,
        start: date,
        end: date,
        entries: list[dict],
    ) -> str:
        highlights = []
        date_links = []
        seen_dates = set()
        for index, entry in enumerate(entries, start=1):
            body = "".join(
                f"<p>{line}</p>"
                for line in self._entry_text(entry).splitlines()
                if line.strip()
            )
            images = self._image_markup(entry)
            local_date = str(entry.get("local_date") or "")
            if local_date and local_date not in seen_dates:
                seen_dates.add(local_date)
                date_links.append(
                    f'<a href="#memory-{index}" data-memory-date="{escape(local_date)}">'
                    f"{escape(local_date.replace('-', '.'))}</a>"
                )
            highlights.append(
                f"""
                <section class="memory reveal" id="memory-{index}"
                         data-date="{escape(local_date)}">
                  <div class="memory-card">
                    <div class="memory-date">{escape(self._display_date(entry))}</div>
                    {f'<div class="memory-copy">{body}</div>' if body else ""}
                    {images}
                  </div>
                </section>
                """
            )
        active_days = len(
            {
                str(entry.get("local_date") or "")
                for entry in entries
                if entry.get("local_date")
            }
        )
        cover_image = self._cover_image_markup(entries)
        template = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
  <title>__TITLE_TEXT__</title>
  <style>
    :root {
      --night: #d8d3cf;
      --night-soft: #e4dfdc;
      --paper: #f4f1ee;
      --paper-deep: #ded8d3;
      --ink: #292526;
      --muted: #6f6667;
      --accent: #a94f6e;
      --gold: #bc9461;
      --sans: "Noto Sans SC","Noto Sans CJK SC","Source Han Sans CN",
        "PingFang SC","Microsoft YaHei",sans-serif;
      --serif: "Noto Serif SC","Noto Serif CJK SC","Source Han Serif SC",
        "Songti SC",serif;
    }
    * { box-sizing: border-box; }
    html {
      background: var(--night);
      scroll-behavior: smooth;
    }
    body {
      margin: 0;
      color: var(--ink);
      background: var(--night);
      font-family: var(--sans);
      font-kerning: normal;
      text-rendering: optimizeLegibility;
    }
    button { font: inherit; }
    .progress-track {
      position: fixed;
      z-index: 90;
      top: 0;
      left: 0;
      right: 0;
      height: 3px;
      background: rgba(41,37,38,.14);
    }
    #memoryProgress {
      display: block;
      width: 100%;
      height: 100%;
      background: var(--accent);
      transform: scaleX(0);
      transform-origin: left;
    }
    .cover {
      min-height: 76svh;
      display: grid;
      grid-template-columns: minmax(0,1.05fr) minmax(280px,.95fr);
      align-items: end;
      gap: clamp(24px, 5vw, 80px);
      padding: clamp(86px, 11vh, 138px) clamp(24px, 6vw, 96px) clamp(40px, 8vh, 92px);
      background: var(--night);
      background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='180' height='180'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.85' numOctaves='3' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)' opacity='.14'/%3E%3C/svg%3E");
      background-blend-mode: soft-light;
      color: var(--ink);
      overflow: hidden;
    }
    .cover.cover-text-only {
      grid-template-columns: minmax(0,940px);
      min-height: 82svh;
    }
    .cover.compact-cover {
      min-height: clamp(210px, 28vh, 280px);
      padding-top: 54px;
      padding-bottom: 28px;
    }
    .cover-copy {
      position: relative;
      z-index: 2;
      align-self: end;
      min-width: 0;
      width: 100%;
    }
    h1 {
      font-family: var(--serif);
      width: 100%;
      margin: 0;
      font-size: clamp(48px, 7.6vw, 106px);
      line-height: .96;
      font-weight: 580;
      letter-spacing: -.055em;
      white-space: nowrap;
      overflow: visible;
    }
    .range {
      margin: 20px 0 0;
      color: var(--muted);
      font-size: clamp(13px, 1.2vw, 16px);
      letter-spacing: .07em;
    }
    .cover-stats {
      display: flex;
      flex-wrap: wrap;
      gap: 18px;
      margin: 28px 0 0;
      color: var(--muted);
      font-size: 13px;
    }
    .cover-stats span + span::before {
      content: "·";
      margin-right: 18px;
      color: var(--gold);
    }
    .cover-image {
      align-self: stretch;
      min-height: 54svh;
      margin: 0;
      overflow: hidden;
      border-radius: 6px;
      background: transparent;
    }
    .cover-image img {
      width: 100%;
      height: 100%;
      object-fit: cover;
      filter: saturate(.86) contrast(.98);
      animation: cover-pan 18s ease-in-out infinite alternate;
    }
    .story-shell {
      background: var(--paper);
      background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='180' height='180'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.85' numOctaves='3' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)' opacity='.08'/%3E%3C/svg%3E");
      background-blend-mode: soft-light;
    }
    .story {
      width: min(1180px, calc(100% - 40px));
      margin: 0 auto;
      padding: clamp(72px, 11vh, 132px) 0 clamp(92px, 13vh, 160px);
      display: grid;
      grid-template-columns: 150px minmax(0,1fr);
      gap: clamp(34px, 6vw, 88px);
    }
    .date-rail {
      position: sticky;
      top: 94px;
      align-self: start;
      display: grid;
      gap: 12px;
      padding-top: 7px;
    }
    .date-rail a {
      display: flex;
      align-items: center;
      gap: 10px;
      color: var(--muted);
      font-size: 12px;
      font-variant-numeric: tabular-nums;
      text-decoration: none;
      transition: color .2s ease, transform .2s ease;
    }
    .date-rail a::before {
      content: "";
      width: 6px;
      height: 6px;
      border-radius: 50%;
      background: var(--paper-deep);
      transition: background .2s ease, transform .2s ease;
    }
    .date-rail a:hover,
    .date-rail a:focus-visible {
      color: var(--accent);
      transform: translateX(3px);
      outline: none;
    }
    .date-rail a:hover::before,
    .date-rail a:focus-visible::before {
      background: var(--accent);
      transform: scale(1.3);
    }
    .memory-stream {
      min-width: 0;
    }
    .memory {
      margin: 0 0 clamp(28px, 4vh, 48px);
      scroll-margin-top: 100px;
      break-inside: avoid;
    }
    .memory:nth-child(even) .memory-card {
      width: min(88%, 780px);
      margin-left: auto;
    }
    .memory-date {
      margin-bottom: 13px;
      color: var(--accent);
      font-size: 12px;
      font-weight: 650;
      letter-spacing: .08em;
    }
    .memory-copy p {
      margin: 0 0 .72em;
      color: var(--ink);
      font-size: clamp(18px, 1.25vw + 12px, 23px);
      line-height: 1.75;
      white-space: pre-wrap;
      overflow-wrap: anywhere;
      word-break: break-word;
    }
    .memory-copy p:last-child { margin-bottom: 0; }
    .photo-caption { color: var(--muted); font-size: 15px !important; }
    .memory-image {
      margin: 28px 0 0;
      overflow: hidden;
      border-radius: 18px;
      clip-path: inset(0 round 18px);
      background: transparent;
      aspect-ratio: 4 / 3;
      width: min(100%, 560px);
    }
    .image-open {
      display: block;
      width: 100%;
      height: 100%;
      padding: 0;
      border: 0;
      border-radius: inherit;
      clip-path: inset(0 round 18px);
      background: transparent;
      cursor: zoom-in;
      overflow: hidden;
    }
    .memory-image img {
      display: block;
      width: 100%;
      height: 100%;
      object-fit: cover;
      border-radius: inherit;
    }
    .image-viewer {
      position: fixed;
      z-index: 120;
      inset: 0;
      display: grid;
      place-items: center;
      padding: 54px 18px 24px;
      background: rgba(235,231,227,.97);
      overflow: hidden;
    }
    .image-viewer[hidden] {
      display: none;
    }
    .image-viewer img {
      display: block;
      width: auto;
      height: auto;
      max-width: 100%;
      max-height: calc(100vh - 92px);
      max-height: calc(100svh - 92px);
      max-height: calc(100dvh - 92px);
      object-fit: contain;
    }
    .image-viewer-close {
      position: fixed;
      top: max(14px, env(safe-area-inset-top));
      right: 16px;
      width: 44px;
      height: 44px;
      border: 0;
      border-radius: 50%;
      background: var(--ink);
      color: var(--paper);
      font-size: 25px;
      cursor: pointer;
    }
    .reveal {
      opacity: 0;
      transform: translateY(28px);
      transition: opacity .72s ease, transform .72s cubic-bezier(.22,.61,.36,1);
    }
    .reveal.is-visible {
      opacity: 1;
      transform: translateY(0);
    }
    .closing {
      min-height: 62svh;
      display: grid;
      place-items: center;
      align-content: center;
      gap: 30px;
      padding: 48px 24px;
      background: var(--accent);
      color: #f8f5f3;
    }
    .closing p {
      max-width: 760px;
      margin: 0;
      font-family: var(--serif);
      font-size: clamp(34px, 5.2vw, 68px);
      line-height: 1.18;
      text-align: center;
      letter-spacing: -.025em;
    }
    .save-album {
      min-height: 40px;
      padding: 0 14px;
      border: 0;
      border-bottom: 1px solid currentColor;
      background: transparent;
      color: inherit;
      font-size: 12px;
      opacity: .48;
      cursor: pointer;
      transition: opacity .2s ease;
    }
    .save-album:hover,
    .save-album:focus-visible {
      opacity: 1;
      outline: none;
    }
    @keyframes cover-pan {
      from { transform: scale(1.02) translate3d(-.6%,0,0); }
      to { transform: scale(1.08) translate3d(.8%,-1%,0); }
    }
    @keyframes memory-drift {
      from { transform: scale(1.01) translate3d(-.35%,0,0); }
      to { transform: scale(1.035) translate3d(.35%,-.4%,0); }
    }
    @media (max-width: 820px) {
      .cover {
        grid-template-columns: minmax(0,1fr);
        align-content: end;
        padding-top: 112px;
      }
      .cover-image {
        min-height: 28svh;
        max-height: 320px;
      }
      .story {
        grid-template-columns: 1fr;
        width: min(100% - 44px, 760px);
      }
      .date-rail { display: none; }
      .memory:nth-child(even) .memory-card {
        width: 100%;
        margin-left: 0;
      }
    }
    @media (max-width: 620px) {
      .album-toolbar {
        right: 12px;
        left: 12px;
        justify-content: center;
        transform: none;
      }
      .album-toolbar button { flex: 1; }
      .cover {
        min-height: 72svh;
        gap: 24px;
        padding: 34px 20px 30px;
      }
      .cover-text-only { min-height: 62svh; }
      .cover.compact-cover {
        min-height: 220px;
        padding: 48px 20px 28px;
      }
      h1 {
        font-size: clamp(32px, 10.5vw, 46px);
        line-height: 1.04;
      }
      .range { margin-top: 16px; }
      .cover-stats { margin-top: 20px; }
      .story { padding-top: 68px; padding-bottom: 88px; }
      .memory { margin-bottom: 46px; }
      .memory-copy p {
        font-size: 17px;
        line-height: 1.72;
      }
      .memory-image { margin-top: 20px; }
      .memory-image {
        width: 100%;
        max-height: 300px;
      }
      .closing { min-height: 48svh; }
    }
    @media print {
      html, body, .story-shell { background: #fff; }
      .progress-track, .album-toolbar, .date-rail { display: none; }
      .cover {
        min-height: 70vh;
        -webkit-print-color-adjust: exact;
        print-color-adjust: exact;
      }
      .story { display: block; width: 100%; padding: 60px 0; }
      .memory { margin-bottom: 72px; }
      .reveal {
        opacity: 1 !important;
        transform: none !important;
      }
    }
    @media (prefers-reduced-motion: reduce) {
      html { scroll-behavior: auto; }
      *, *::before, *::after {
        animation: none !important;
        transition: none !important;
      }
      .reveal {
        opacity: 1;
        transform: none;
      }
    }
  </style>
</head>
<body>
  <div class="progress-track" aria-hidden="true"><span id="memoryProgress"></span></div>
  <header class="cover __COVER_CLASS__" data-autoplay="true">
    <div class="cover-copy">
      <h1 id="albumTitle" title="__TITLE_ATTR__">__TITLE_TEXT__</h1>
      <p class="range">__RANGE__</p>
      <p class="cover-stats">
        <span>__MEMORY_COUNT__ 篇记忆</span>
        <span>__ACTIVE_DAYS__ 个日子</span>
      </p>
    </div>
    __COVER_IMAGE__
  </header>
  <div class="story-shell">
    <main class="story">
      <aside class="date-rail" aria-label="按日期浏览">
        __DATE_LINKS__
      </aside>
      <div class="memory-stream">
        __HIGHLIGHTS__
      </div>
    </main>
  </div>
  <footer class="closing">
    <p>这些日子，小樱替你记得。</p>
    <button class="save-album" id="saveAlbumButton" type="button">Save as HTML</button>
  </footer>
  <div class="image-viewer" id="imageViewer" hidden>
    <button class="image-viewer-close" id="imageViewerClose" type="button"
            aria-label="Close full image">×</button>
    <img id="imageViewerImage" alt="">
  </div>
  <script>
    (() => {
      const albumTitle = document.getElementById("albumTitle");
      function fitAlbumTitle() {
        if (!albumTitle) return;
        albumTitle.style.fontSize = "";
        let size = parseFloat(getComputedStyle(albumTitle).fontSize);
        const available = Math.max(
          120,
          albumTitle.parentElement.getBoundingClientRect().width
        );
        while (albumTitle.scrollWidth > available && size > 18) {
          size -= 1;
          albumTitle.style.fontSize = `${size}px`;
        }
      }
      let titleFrame = 0;
      const scheduleTitleFit = () => {
        if (titleFrame) cancelAnimationFrame(titleFrame);
        titleFrame = requestAnimationFrame(fitAlbumTitle);
      };
      scheduleTitleFit();
      window.addEventListener("resize", scheduleTitleFit, { passive: true });
      if (document.fonts && document.fonts.ready) {
        document.fonts.ready.then(scheduleTitleFit);
      }

      const reduceMotion = window.matchMedia &&
        window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      const revealItems = [...document.querySelectorAll(".reveal")];
      if (reduceMotion || !("IntersectionObserver" in window)) {
        revealItems.forEach(item => item.classList.add("is-visible"));
      } else {
        const observer = new IntersectionObserver(entries => {
          entries.forEach(entry => {
            if (entry.isIntersecting) {
              entry.target.classList.add("is-visible");
              observer.unobserve(entry.target);
            }
          });
        }, { threshold: 0.14 });
        revealItems.forEach(item => observer.observe(item));
      }

      const progress = document.getElementById("memoryProgress");
      let progressFrame = 0;
      const updateProgress = () => {
        progressFrame = 0;
        const max = document.documentElement.scrollHeight - window.innerHeight;
        const ratio = max > 0 ? Math.min(1, Math.max(0, window.scrollY / max)) : 0;
        progress.style.transform = `scaleX(${ratio})`;
      };
      window.addEventListener("scroll", () => {
        if (!progressFrame) progressFrame = requestAnimationFrame(updateProgress);
      }, { passive: true });
      updateProgress();

      const AudioCtor = window.AudioContext || window.webkitAudioContext;
      let audioContext = null;
      let masterGain = null;
      let droneNodes = [];
      let chimeTimer = 0;
      let playing = false;

      const createSoundscape = () => {
        if (!AudioCtor) return false;
        if (!audioContext) {
          audioContext = new AudioCtor();
          masterGain = audioContext.createGain();
          masterGain.gain.value = 0.0001;
          masterGain.connect(audioContext.destination);
          droneNodes = [110, 164.81].map((frequency, index) => {
            const oscillator = audioContext.createOscillator();
            const gain = audioContext.createGain();
            oscillator.type = index ? "sine" : "triangle";
            oscillator.frequency.value = frequency;
            gain.gain.value = index ? 0.022 : 0.012;
            oscillator.connect(gain).connect(masterGain);
            oscillator.start();
            return { oscillator, gain };
          });
        }
        return true;
      };

      const playChime = () => {
        if (!audioContext || !playing) return;
        const notes = [261.63, 329.63, 392, 523.25];
        const frequency = notes[Math.floor(Math.random() * notes.length)];
        const now = audioContext.currentTime;
        const oscillator = audioContext.createOscillator();
        const gain = audioContext.createGain();
        oscillator.type = "sine";
        oscillator.frequency.setValueAtTime(frequency, now);
        gain.gain.setValueAtTime(0.0001, now);
        gain.gain.exponentialRampToValueAtTime(0.032, now + 0.08);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + 4.2);
        oscillator.connect(gain).connect(masterGain);
        oscillator.start(now);
        oscillator.stop(now + 4.4);
      };

      const setPlaying = next => {
        playing = next;
        if (chimeTimer) {
          clearInterval(chimeTimer);
          chimeTimer = 0;
        }
        if (audioContext && masterGain) {
          const now = audioContext.currentTime;
          masterGain.gain.cancelScheduledValues(now);
          masterGain.gain.setValueAtTime(
            Math.max(0.0001, masterGain.gain.value),
            now
          );
          masterGain.gain.exponentialRampToValueAtTime(
            next ? 0.065 : 0.0001,
            now + (next ? 1.2 : 0.5)
          );
        }
        if (next) {
          playChime();
          chimeTimer = setInterval(playChime, 5200);
        }
      };

      const startMemorySound = async () => {
        if (!createSoundscape()) {
          return false;
        }
        if (audioContext.state === "suspended") {
          try {
            await audioContext.resume();
          } catch (error) {}
        }
        if (audioContext.state !== "running") return false;
        setPlaying(true);
        return true;
      };

      const resumeMemorySound = () => {
        if (!playing) {
          startMemorySound();
        }
      };
      document.addEventListener("pointerdown", resumeMemorySound, {
        once: true,
        passive: true
      });
      window.addEventListener("load", () => {
        startMemorySound();
      }, { once: true });
      startMemorySound();

      const viewer = document.getElementById("imageViewer");
      const viewerImage = document.getElementById("imageViewerImage");
      const closeViewer = () => {
        viewer.hidden = true;
        viewerImage.removeAttribute("src");
      };
      document.querySelectorAll(".image-open").forEach(button => {
        button.addEventListener("click", () => {
          const image = button.querySelector("img");
          if (!image) return;
          viewerImage.src = image.dataset.fullSrc || image.src;
          viewerImage.alt = image.alt;
          viewer.hidden = false;
        });
      });
      viewer.addEventListener("click", event => {
        if (event.target === viewer) closeViewer();
      });
      document.getElementById("imageViewerClose").addEventListener(
        "click",
        closeViewer
      );
      document.addEventListener("keydown", event => {
        if (event.key === "Escape" && !viewer.hidden) closeViewer();
      });

      document.getElementById("saveAlbumButton").addEventListener("click", () => {
        const clone = document.documentElement.cloneNode(true);
        const clonedTitle = clone.querySelector("#albumTitle");
        if (clonedTitle) clonedTitle.style.fontSize = "";
        clone.querySelectorAll(".reveal").forEach(item => {
          item.classList.remove("is-visible");
        });
        const clonedViewer = clone.querySelector("#imageViewer");
        if (clonedViewer) {
          clonedViewer.hidden = true;
          const clonedImage = clonedViewer.querySelector("img");
          if (clonedImage) clonedImage.removeAttribute("src");
        }
        const html = "<!doctype html>\\n" + clone.outerHTML;
        const blob = new Blob([html], { type: "text/html;charset=utf-8" });
        const link = document.createElement("a");
        const safeTitle = (document.title || "xiaoying-memory")
          .replace(/[\\\\/:*?"<>|]+/g, "-");
        link.href = URL.createObjectURL(blob);
        link.download = `${safeTitle}.html`;
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(link.href), 1200);
      });
    })();
  </script>
</body>
</html>
"""
        cover_class = "cover-with-image" if cover_image else "cover-text-only"
        if len(entries) <= 6:
            cover_class += " compact-cover"
        return (
            template.replace("__TITLE_TEXT__", escape(title))
            .replace("__TITLE_ATTR__", escape(title, quote=True))
            .replace("__RANGE__", escape(self._range_label(start, end)))
            .replace("__MEMORY_COUNT__", str(len(entries)))
            .replace("__ACTIVE_DAYS__", str(active_days))
            .replace("__COVER_CLASS__", cover_class)
            .replace("__COVER_IMAGE__", cover_image)
            .replace("__DATE_LINKS__", "".join(date_links))
            .replace("__HIGHLIGHTS__", "".join(highlights))
        )

    def _cover_image_markup(self, entries: list[dict]) -> str:
        for entry in entries:
            for attachment in entry.get("attachments") or []:
                if not str(attachment.get("mime_type") or "").startswith("image/"):
                    continue
                relative = str(attachment.get("thumbnail_path") or "").strip()
                if not relative:
                    continue
                candidate = (self.root / relative).resolve()
                if (
                    self.root not in candidate.parents
                    or not candidate.is_file()
                    or candidate.stat().st_size > 2 * 1024 * 1024
                ):
                    continue
                encoded = base64.b64encode(candidate.read_bytes()).decode("ascii")
                name = escape(str(attachment.get("file_name") or "随记图片"))
                return (
                    '<figure class="cover-image">'
                    f'<img src="data:image/jpeg;base64,{encoded}" alt="{name}">'
                    "</figure>"
                )
        return ""

    def _image_markup(self, entry: dict) -> str:
        images = []
        for attachment in entry.get("attachments") or []:
            if not str(attachment.get("mime_type") or "").startswith("image/"):
                continue
            relative = str(attachment.get("thumbnail_path") or "").strip()
            if not relative:
                continue
            candidate = (self.root / relative).resolve()
            if (
                self.root not in candidate.parents
                or not candidate.is_file()
                or candidate.stat().st_size > 2 * 1024 * 1024
            ):
                continue
            encoded = base64.b64encode(candidate.read_bytes()).decode("ascii")
            name = escape(str(attachment.get("file_name") or "随记图片"))
            full_source = f"data:image/jpeg;base64,{encoded}"
            storage_path = str(attachment.get("storage_path") or "").strip()
            if storage_path:
                full_candidate = (self.root / storage_path).resolve()
                if (
                    self.root in full_candidate.parents
                    and full_candidate.is_file()
                    and full_candidate.stat().st_size <= 5 * 1024 * 1024
                ):
                    optimized = self._optimized_full_image(full_candidate)
                    if optimized:
                        full_source = optimized
            images.append(
                f'<figure class="memory-image"><button class="image-open" '
                f'type="button" aria-label="View {name} full size">'
                f'<img src="data:image/jpeg;base64,{encoded}" alt="{name}" '
                f'data-full-src="{full_source}" loading="lazy"></button>'
                "</figure>"
            )
            if len(images) >= MAX_IMAGES_PER_ENTRY:
                break
        return "".join(images)

    @staticmethod
    def _optimized_full_image(path: Path) -> str:
        try:
            with Image.open(path) as source:
                image = ImageOps.exif_transpose(source)
                if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
                    background = Image.new("RGB", image.size, "white")
                    rgba = image.convert("RGBA")
                    background.paste(rgba, mask=rgba.getchannel("A"))
                    image = background
                else:
                    image = image.convert("RGB")
                image.thumbnail(
                    (MAX_EMBEDDED_IMAGE_EDGE, MAX_EMBEDDED_IMAGE_EDGE),
                    Image.Resampling.LANCZOS,
                )
                output = BytesIO()
                image.save(
                    output,
                    "JPEG",
                    quality=88,
                    optimize=True,
                    progressive=True,
                )
        except Exception:
            return ""
        encoded = base64.b64encode(output.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{encoded}"

    @staticmethod
    def _entry_text(entry: dict) -> str:
        body = str(entry.get("body") or "").strip()
        if body:
            return body
        return str(entry.get("transcript") or "").strip()

    @staticmethod
    def _has_image(entry: dict) -> bool:
        return any(
            str(item.get("mime_type") or "").startswith("image/")
            for item in entry.get("attachments") or []
        )

    @staticmethod
    def _top_tags(entries: list[dict]) -> list[dict]:
        counts: dict[str, int] = {}
        for entry in entries:
            for tag in entry.get("tags") or []:
                name = str(tag or "").strip()
                if name and name not in IGNORED_TAGS:
                    counts[name] = counts.get(name, 0) + 1
        return [
            {"name": name, "count": count}
            for name, count in sorted(
                counts.items(),
                key=lambda pair: (-pair[1], pair[0]),
            )[:8]
        ]

    @staticmethod
    def _default_title(
        start: date,
        end: date,
        tags: list[dict],
    ) -> str:
        if start.year == end.year and start.month == end.month:
            prefix = f"{start.year}年{start.month}月"
        elif start.year == end.year:
            prefix = f"{start.year}年{start.month}—{end.month}月"
        else:
            prefix = f"{start.year}—{end.year}"
        if tags:
            return f"{prefix} · {tags[0]['name']}纪念册"
        return f"{prefix} · 小樱纪念册"

    @staticmethod
    def _range_label(start: date, end: date) -> str:
        return f"{start:%Y.%m.%d} — {end:%Y.%m.%d}"

    @staticmethod
    def _display_date(entry: dict) -> str:
        created = str(entry.get("created_at_utc") or "")
        local_date = str(entry.get("local_date") or "")
        hour = ""
        if "T" in created:
            try:
                utc_hour = int(created.split("T", 1)[1][:2])
                hour = f" · {(utc_hour + 8) % 24:02d}:00"
            except (ValueError, IndexError):
                hour = ""
        if local_date:
            return local_date.replace("-", ".") + hour
        return created[:16].replace("T", " ")
