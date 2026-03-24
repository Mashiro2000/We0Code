"""BtwPanel 单元测试"""
from we0_agent.ui.btw_panel import BtwPanel, BtwPanelState


class TestBtwPanelLifecycle:
    """面板状态机：answering → answered → dismissed"""

    def test_initial_state(self):
        panel = BtwPanel("test question")
        assert panel.is_visible
        assert panel.is_answering
        assert not panel.is_answered

    def test_append_text(self):
        panel = BtwPanel("q")
        panel.append_text("hello ")
        panel.append_text("world")
        assert panel._answer == "hello world"
        assert panel.is_answering

    def test_finish_with_text(self):
        panel = BtwPanel("q")
        panel.append_text("partial")
        panel.finish("full answer")
        assert panel._answer == "full answer"
        assert panel.is_answered
        assert panel.is_visible

    def test_finish_without_text_uses_accumulated(self):
        panel = BtwPanel("q")
        panel.append_text("accumulated")
        panel.finish()
        assert panel._answer == "accumulated"
        assert panel.is_answered

    def test_finish_error(self):
        panel = BtwPanel("q")
        panel.finish_error("oops")
        assert panel._answer == "oops"
        assert panel.is_answered

    def test_finish_error_default_message(self):
        panel = BtwPanel("q")
        panel.finish_error()
        assert panel._answer == "Failed to get answer."
        assert panel.is_answered

    def test_dismiss_while_answering_ignored(self):
        panel = BtwPanel("q")
        result = panel.handle_dismiss()
        assert result is False
        assert panel.is_answering
        assert panel.is_visible

    def test_dismiss_after_answered(self):
        panel = BtwPanel("q")
        panel.finish("done")
        result = panel.handle_dismiss()
        assert result is True
        assert panel._state == BtwPanelState.DISMISSED
        assert not panel.is_visible

    def test_append_after_finish_is_noop(self):
        panel = BtwPanel("q")
        panel.finish("done")
        panel.append_text("extra")
        assert panel._answer == "done"


    def test_double_dismiss_returns_false(self):
        panel = BtwPanel("q")
        panel.finish("done")
        assert panel.handle_dismiss() is True
        assert panel.handle_dismiss() is False

    def test_double_finish_overwrites(self):
        panel = BtwPanel("q")
        panel.finish("first")
        panel.finish("second")
        assert panel._answer == "second"

    def test_finish_error_then_dismiss(self):
        panel = BtwPanel("q")
        panel.finish_error("oops")
        assert panel.is_answered
        assert panel.handle_dismiss() is True
        assert not panel.is_visible


class TestBtwPanelRender:
    """确保 render() 在各状态下不报错，返回可渲染对象"""

    def test_render_answering(self):
        panel = BtwPanel("what is python?")
        result = panel.render()
        assert result is not None

    def test_render_answered(self):
        panel = BtwPanel("what is python?")
        panel.finish("Python is a language.")
        result = panel.render()
        assert result is not None

    def test_render_empty_answer(self):
        panel = BtwPanel("q")
        panel.finish("")
        result = panel.render()
        assert result is not None

    def test_render_multiline_answer(self):
        panel = BtwPanel("q")
        panel.finish("line1\nline2\nline3")
        result = panel.render()
        assert result is not None

    def test_render_very_long_answer(self):
        panel = BtwPanel("q")
        panel.finish("x" * 5000 + "\n" + "y" * 3000)
        result = panel.render()
        assert result is not None

    def test_render_with_special_chars(self):
        panel = BtwPanel("emoji question 🤔")
        panel.finish("答案包含 emoji 🎉 和 [markup] 以及 **bold**")
        result = panel.render()
        assert result is not None