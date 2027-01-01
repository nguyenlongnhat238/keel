"""The steps of setup in one place for setupctl and the tests: generate, plan, apply, undo and check."""
from .applying import _is_workdata, apply  # noqa: F401
from .generate import build_settings, generate  # noqa: F401
from .health import status, validate  # noqa: F401
from .merge import block_apply, block_remove, json_merge, json_unmerge, three_way  # noqa: F401
from .planning import folder_trusted, plan  # noqa: F401
from .undo import list_backups, reset, restore  # noqa: F401
