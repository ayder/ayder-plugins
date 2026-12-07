"""analyze_image: ask a vision model about local image files."""
from ayder_cli.core.result import ToolError, ToolSuccess


def analyze_image(
    paths: list[str] | str, prompt: str, project_ctx=None
) -> ToolSuccess | ToolError:
    return ToolError("analyze_image is not implemented yet", "execution")
