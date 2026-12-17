# Changelog

## 0.1.0 - 2026-12-18

- Create the sanitized public desktop service from the journal-only backend
  modules, with optional local pairing and per-device tokens.
- Add the Windows tray executable build, single-instance protection, pairing,
  network consent, startup option, logs and data-preserving uninstall.
- Add lazy timeline thumbnails, image gallery lightbox, attachment deletion,
  IndexedDB attachment drafts, system/light/dark themes, composer shortcuts and
  capability-based upload preflight with offline status preservation.
- Add a desktop-first shell with a dedicated timeline viewport, restrained
  editorial rail, separate attachment/voice/send controls, lazy review loading,
  a full narrow-window navigation drawer and neutral self-hosted copy.
- Add per-attachment saving and lightbox downloads, real audio progress with
  elapsed/total time, existing-tag suggestions, desktop keyboard shortcuts and
  focus-safe dialog/Escape behavior.
- Add phone-backed attachment deletion, static desktop rules and public audit
  and CI coverage.
- Keep optional speech helper loading user-configured, and replace personal
  paths and location fixtures in the public test suite with synthetic values.
- Allow the Windows release workflow to produce an explicitly marked unsigned
  package with SHA-256 checksums until public code-signing secrets are set.
