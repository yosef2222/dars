"""Recording modes must match the already validated classroom transport."""


def validate_recording(mode, classroom_mode, debug):
    if (mode, classroom_mode, debug) not in {
        ("local-sdk", "local", True),
        ("remote-sdk", "remote", False),
    }:
        raise ValueError("Recording mode does not match the classroom transport and DEBUG setting")
