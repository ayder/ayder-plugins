"""Tool definitions for the image-tool plugin."""
from typing import Tuple

from ayder_cli.tools.definition import ToolDefinition

TOOL_DEFINITIONS: Tuple[ToolDefinition, ...] = (
    ToolDefinition(
        name="analyze_image",
        description=(
            "Ask a vision model about one or more local image files (screenshots, "
            "diagrams, photos, charts) and get its text answer. The vision model "
            "runs as a separate request: it sees only the images and your prompt, "
            "not this conversation, so put everything it needs in the prompt (what "
            "to look for, the question, the answer format). The files are sent as "
            "stored, with their supplied paths and metadata, to the vision "
            "endpoint configured for image-tool. Accepted "
            "formats: PNG, JPEG, WebP, GIF."
        ),
        description_template="Asking a vision model about {paths}",
        parameters={
            "type": "object",
            "properties": {
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "description": (
                        "Image files, relative to the project root or absolute. "
                        "Several images are sent together, in this order, "
                        "labelled Image 1, Image 2, ..."
                    ),
                },
                "prompt": {
                    "type": "string",
                    "description": (
                        "What the vision model should look for or answer. It "
                        "does not see this conversation."
                    ),
                },
            },
            "required": ["paths", "prompt"],
        },
        func_ref="image_tool:analyze_image",
        tags=("image-tool",),
        permission="http",
        safe_mode_blocked=True,
        parameter_aliases=(
            ("path", "paths"),
            ("image", "paths"),
            ("images", "paths"),
            ("question", "prompt"),
        ),
    ),
)
