"""InlineCompleter 单元测试"""
from we0_agent.ui.inline_completer import CompletionItem, InlineCompleter


def _make_slash_items() -> list[CompletionItem]:
    return [
        CompletionItem(text="/btw ", display="/btw", description="Side question"),
        CompletionItem(text="/help ", display="/help", description="Show help"),
        CompletionItem(text="/model ", display="/model", description="Switch model"),
        CompletionItem(text="/compact ", display="/compact", description="Compact context"),
    ]


class TestSlashCompletion:
    def test_not_active_on_empty(self):
        c = InlineCompleter(slash_items=_make_slash_items())
        c.update("")
        assert not c.is_active

    def test_active_on_slash(self):
        c = InlineCompleter(slash_items=_make_slash_items())
        c.update("/")
        assert c.is_active

    def test_filters_by_prefix(self):
        c = InlineCompleter(slash_items=_make_slash_items())
        c.update("/bt")
        assert c.is_active
        assert len(c._candidates) == 1
        assert c._candidates[0].display == "/btw"

    def test_no_match(self):
        c = InlineCompleter(slash_items=_make_slash_items())
        c.update("/zzz")
        assert not c.is_active

    def test_deactivate_on_space(self):
        c = InlineCompleter(slash_items=_make_slash_items())
        c.update("/btw ")
        assert not c.is_active

    def test_accept_returns_text(self):
        c = InlineCompleter(slash_items=_make_slash_items())
        c.update("/bt")
        result = c.accept()
        assert result == "/btw "
        assert not c.is_active

    def test_move_down_wraps(self):
        c = InlineCompleter(slash_items=_make_slash_items())
        c.update("/")
        assert c._focus == 0
        c.move_down()
        assert c._focus == 1
        for _ in range(10):
            c.move_down()
        assert 0 <= c._focus < len(c._candidates)

    def test_move_up_wraps(self):
        c = InlineCompleter(slash_items=_make_slash_items())
        c.update("/")
        c.move_up()
        assert c._focus == len(c._candidates) - 1

    def test_dismiss(self):
        c = InlineCompleter(slash_items=_make_slash_items())
        c.update("/")
        assert c.is_active
        c.dismiss()
        assert not c.is_active

    def test_accept_with_no_candidates(self):
        c = InlineCompleter(slash_items=_make_slash_items())
        result = c.accept()
        assert result is None


class TestAtCompletion:
    def test_not_active_without_file_root(self):
        c = InlineCompleter(slash_items=[], file_root=None)
        c.update("@src")
        assert not c.is_active

    def test_active_on_at_with_file_root(self, tmp_path):
        (tmp_path / "main.py").touch()
        (tmp_path / "utils.py").touch()
        c = InlineCompleter(file_root=tmp_path)
        c.update("hello @")
        assert c.is_active
        displays = [item.display for item in c._candidates]
        assert "main.py" in displays
        assert "utils.py" in displays

    def test_filters_at_prefix(self, tmp_path):
        (tmp_path / "main.py").touch()
        (tmp_path / "utils.py").touch()
        c = InlineCompleter(file_root=tmp_path)
        c.update("hello @ma")
        assert c.is_active
        assert len(c._candidates) == 1
        assert c._candidates[0].display == "main.py"

    def test_hidden_files_excluded(self, tmp_path):
        (tmp_path / ".git").mkdir()
        (tmp_path / "readme.md").touch()
        c = InlineCompleter(file_root=tmp_path)
        c.update("@")
        displays = [item.display for item in c._candidates]
        assert ".git/" not in displays
        assert "readme.md" in displays


class TestRender:
    def test_render_none_when_inactive(self):
        c = InlineCompleter(slash_items=_make_slash_items())
        assert c.render() is None

    def test_render_returns_renderable(self):
        c = InlineCompleter(slash_items=_make_slash_items())
        c.update("/")
        result = c.render()
        assert result is not None