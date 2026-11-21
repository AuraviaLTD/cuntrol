"""Private explicit Paperclip board-key file; shared with the fixed host reader."""
import json
import os
import re
import stat


def load_board_credential():
    """Optional explicit board key. Invalid configured credentials never fall back."""
    filename = os.environ.get("CUNTROL_PAPERCLIP_BOARD_KEY_FILE")
    if filename is None:
        return None
    if not filename:
        raise ValueError("Empty board credential path")
    fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077 or info.st_size > 8192):
            raise ValueError("Board credential file must be private and owned")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            raw = handle.read(8193)
        if len(raw) > 8192:
            raise ValueError("Oversized board credential file")
        credential = json.loads(raw)
        if (not isinstance(credential, dict) or set(credential) != {"token", "user_id"}
                or not isinstance(credential["token"], str)
                or not re.fullmatch(r"[A-Za-z0-9._~+/-]{20,4096}=*", credential["token"])
                or not isinstance(credential["user_id"], str)
                or not credential["user_id"].strip() or len(credential["user_id"]) > 256):
            raise ValueError("Invalid board credential structure")
        return credential
    finally:
        os.close(fd)

