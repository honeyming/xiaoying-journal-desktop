from app.journal_markdown import JournalMarkdownWriter


def test_append_preserves_free_record(tmp_path):
    path = tmp_path / "日记" / "2026-11-21.md"
    path.parent.mkdir()
    path.write_text(
        "# 2026-11-21\n\n"
        "<!-- xiaoying:auto:start -->\n"
        "<!-- xiaoying:auto:end -->\n\n"
        "## 自由记录\n\n手动内容\n",
        encoding="utf-8",
    )
    writer = JournalMarkdownWriter(tmp_path / "日记")

    result = writer.append(
        entry_id="entry-1",
        local_date="2026-11-21",
        display_time="15:42",
        source_name="手机",
        body="自动内容",
        tags=["生活"],
        attachments=[],
    )

    text = path.read_text(encoding="utf-8")
    assert result["success"] is True
    assert "<!-- xiaoying:entry:entry-1 -->" in text
    assert "### 15:42 · 手机" in text
    assert "自动内容\n#生活" in text
    assert "## 自由记录\n\n手动内容\n" in text


def test_append_refuses_missing_marker_without_overwrite(tmp_path):
    path = tmp_path / "日记" / "2026-11-21.md"
    path.parent.mkdir()
    path.write_text("# 用户内容\n", encoding="utf-8")
    writer = JournalMarkdownWriter(tmp_path / "日记")

    result = writer.append(
        entry_id="entry-1",
        local_date="2026-11-21",
        display_time="15:42",
        source_name="手机",
        body="自动内容",
        tags=[],
        attachments=[],
    )

    assert result["success"] is False
    assert result["error"] == "managed_block_missing"
    assert path.read_text(encoding="utf-8") == "# 用户内容\n"


def test_append_is_idempotent_by_entry_marker(tmp_path):
    writer = JournalMarkdownWriter(tmp_path / "日记")
    params = dict(
        entry_id="entry-1",
        local_date="2026-11-21",
        display_time="15:42",
        source_name="手机",
        body="只出现一次",
        tags=[],
        attachments=[],
    )

    first = writer.append(**params)
    second = writer.append(**params)

    text = (tmp_path / "日记" / "2026-11-21.md").read_text(encoding="utf-8")
    assert first["success"] is True
    assert second["already_written"] is True
    assert text.count("只出现一次") == 1


def test_append_uses_relative_image_link(tmp_path):
    writer = JournalMarkdownWriter(tmp_path / "日记")

    writer.append(
        entry_id="image-1",
        local_date="2026-11-21",
        display_time="15:46",
        source_name="手机",
        body="",
        tags=["生活"],
        attachments=[
            {
                "file_name": "随手拍.jpg",
                "mime_type": "image/jpeg",
                "storage_path": "附件/2026-11/photo.jpg",
            }
        ],
    )

    text = (tmp_path / "日记" / "2026-11-21.md").read_text(encoding="utf-8")
    assert "![随手拍.jpg](../附件/2026-11/photo.jpg)" in text


def test_append_uses_voice_label_without_file_extension(tmp_path):
    writer = JournalMarkdownWriter(tmp_path / "日记")

    writer.append(
        entry_id="voice-1",
        local_date="2026-11-22",
        display_time="09:12",
        source_name="手机",
        body="",
        tags=[],
        attachments=[
            {
                "file_name": "语音.wav",
                "mime_type": "audio/wav",
                "storage_path": "附件/2026-11/voice.wav",
            }
        ],
    )

    text = (tmp_path / "日记" / "2026-11-22.md").read_text(encoding="utf-8")
    assert "[语音](../附件/2026-11/voice.wav)" in text
    assert "语音.wav" not in text


def test_append_persists_note_flags_in_managed_metadata(tmp_path):
    writer = JournalMarkdownWriter(tmp_path / "日记")

    writer.append(
        entry_id="flagged-1",
        local_date="2026-11-28",
        display_time="10:30",
        source_name="手机",
        body="值得收藏。",
        tags=[],
        attachments=[],
        is_favorite=True,
        is_pinned=True,
        is_archived=False,
    )

    text = (tmp_path / "日记" / "2026-11-28.md").read_text(encoding="utf-8")
    assert "<!-- xiaoying:favorite:true -->" in text
    assert "<!-- xiaoying:pinned:true -->" in text
    assert "<!-- xiaoying:archived:false -->" in text


def test_remove_entry_preserves_neighbours_and_free_record(tmp_path):
    writer = JournalMarkdownWriter(tmp_path / "日记")
    for entry_id, body in (
        ("entry-1", "保留第一条"),
        ("entry-2", "删除这一条"),
        ("entry-3", "保留第三条"),
    ):
        writer.append(
            entry_id=entry_id,
            local_date="2026-11-22",
            display_time=f"09:0{entry_id[-1]}",
            source_name="手机",
            body=body,
            tags=[],
            attachments=[],
        )
    path = tmp_path / "日记" / "2026-11-22.md"
    with path.open("a", encoding="utf-8") as handle:
        handle.write("\n## 自由记录\n\n手动内容\n")

    result = writer.remove(
        entry_id="entry-2",
        local_date="2026-11-22",
    )

    text = path.read_text(encoding="utf-8")
    assert result["success"] is True
    assert "删除这一条" not in text
    assert "<!-- xiaoying:entry:entry-1 -->" in text
    assert "<!-- xiaoying:entry:entry-3 -->" in text
    assert "## 自由记录\n\n手动内容\n" in text
