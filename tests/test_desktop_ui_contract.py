from pathlib import Path


HTML = Path(__file__).resolve().parents[1].joinpath(
    "app",
    "journal_web.html",
).read_text(encoding="utf-8")
RULES = Path(__file__).resolve().parents[1].joinpath(
    "app",
    "static",
    "journal_desktop_rules.js",
).read_text(encoding="utf-8")


def test_timeline_images_use_lazy_thumbnail_pipeline():
    assert 'loading="lazy" decoding="async"' in HTML
    assert "api.attachmentThumbnail(image.dataset.thumbnail)" in HTML
    assert "async function loadTimelineOriginal(image,version)" in HTML
    assert 'new IntersectionObserver(entries=>' in HTML
    assert 'querySelectorAll("#timeline img[data-thumbnail]")' in HTML
    assert 'document.querySelectorAll("[data-attachment]").forEach(async image=>' not in HTML


def test_image_gallery_and_lightbox_support_navigation():
    for marker in [
        'id="imageLightbox"',
        'id="imageLightboxPrevious"',
        'id="imageLightboxNext"',
        'data-image-open="${id}"',
        "function openImageLightbox(entryId,attachmentId)",
        "function stepImageLightbox(delta)",
        'event.key==="ArrowLeft"',
        'event.key==="ArrowRight"',
    ]:
        assert marker in HTML


def test_attachment_delete_updates_the_timeline():
    assert "async deleteAttachment(entryId,attachmentId)" in HTML
    assert "/attachments/${encodeURIComponent(attachmentId)}" in HTML
    assert "data-delete-attachment" in HTML
    assert "async function deleteTimelineAttachment(button)" in HTML
    assert "String(item.id)===String(updated.id)?updated:item" in HTML


def test_composer_draft_paste_drag_and_shortcuts_are_local():
    assert 'const COMPOSER_DRAFT_KEY = "xiaoying-desktop-composer-draft-v1"' in HTML
    assert "function saveComposerDraftNow()" in HTML
    assert "function restoreComposerDraft()" in HTML
    assert "function restorePersistedDraftFiles()" in HTML
    assert "async function writePersistedDraftFiles(files)" in HTML
    assert "async function readPersistedDraftFiles()" in HTML
    assert "indexedDB.open(DRAFT_DB_NAME,1)" in HTML
    assert "await queueClearPersistedDraftFiles()" in HTML
    assert 'event.key.toLowerCase()==="s"' in HTML
    assert '"paste"' in HTML
    assert '"dragover"' in HTML
    assert '"drop"' in HTML
    assert 'window.addEventListener("pagehide"' in HTML


def test_theme_supports_system_light_and_dark_modes():
    for marker in [
        'const THEME_KEY = "xiaoying-desktop-theme"',
        'html[data-theme="dark"]',
        'id="themeButton"',
        "function cycleDesktopTheme()",
        'window.matchMedia("(prefers-color-scheme: dark)")',
        'document.documentElement.dataset.theme=resolved',
    ]:
        assert marker in HTML


def test_capabilities_preflight_and_offline_status_degrade_safely():
    for marker in [
        "const FALLBACK_CAPABILITIES",
        "async capabilities()",
        "function validateDraftFiles(files)",
        "if(validation){",
        "multipart_max_aggregate_bytes",
        'serverOffline=true',
        'classList.add("error","offline")',
        "lastLoadedDate===requestedDate&&currentItems.length>0",
    ]:
        assert marker in HTML


def test_pure_desktop_rules_live_in_a_separate_static_module():
    assert '<script src="/v1/journal/desktop-rules.js"></script>' in HTML
    assert "const DesktopRules = window.XiaoyingDesktopRules;" in HTML
    assert "function effectiveCapabilities(" in RULES
    assert "function validateDraftFiles(" in RULES
    assert "function resolveTheme(" in RULES
    assert "function nextThemePreference(" in RULES


def test_desktop_shell_reserves_space_for_timeline_and_composer():
    assert "grid-template-rows:auto auto minmax(0,1fr) auto" in HTML
    assert "--content-width:920px" in HTML
    assert ".entry-meta{" in HTML
    assert "grid-template-columns:minmax(0,1fr)" in HTML
    assert ".timeline::before" not in HTML
    assert "position:relative;z-index:2;" in HTML
    assert "calendar-day-number{font-size:12px" in HTML
    assert "font-size:11px;line-height:1.15" in HTML
    assert 'id="composerAction"' in HTML
    assert 'id="sendButton"' in HTML
    assert 'id="sidebarClose"' in HTML


def test_desktop_ui_uses_plain_state_labels_and_generic_copy():
    assert "📌" not in HTML
    assert "★" not in HTML
    assert "D:\\\\" not in HTML
    assert 'class="entry-flag">收藏' in HTML
    assert 'class="entry-flag">置顶' in HTML


def test_attachment_download_and_real_audio_progress_are_wired():
    for marker in [
        "function attachmentDownloadMarkup(entryId,file,label)",
        "function attachmentToolsMarkup(entryId,file,label)",
        "async function downloadTimelineAttachment(button)",
        'id="imageLightboxDownload"',
        'class="audio-progress"',
        "function syncAudioProgress(audio)",
        'data-download-attachment="${esc(file.id)}"',
        "width:100%;height:100%;min-width:0;min-height:0",
        "function entryVisibleBody(item)",
        'replace(/!\\[[^\\]]*\\]\\(attachment:[^)]+\\)/g,"")',
    ]:
        assert marker in HTML


def test_desktop_shortcuts_dialog_focus_and_tag_suggestions():
    for marker in [
        'aria-keyshortcuts="Control+K"',
        'aria-keyshortcuts="Control+N Control+Enter"',
        'aria-keyshortcuts="Alt+ArrowLeft"',
        "function trapDialogFocus(event)",
        'id="tagSuggestions"',
        "function renderTagSuggestions()",
        'aria-current="date"',
    ]:
        assert marker in HTML
