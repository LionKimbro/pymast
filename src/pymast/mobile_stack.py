"""Plain mobile stacks and the frames that carry their continuations."""


def create_stack() -> dict:
    return {"TYPE": "MOBILE-STACK", "STACK": [], "REGISTERS": {}}


def create_frame(target: str, operation: str) -> dict:
    return {
        "TARGET-MACHINE": target,
        "TARGET-INSTANCE": None,
        "OPERATION": operation,
        "PAYLOAD": None,
    }


def top_frame(stack: dict) -> dict:
    return stack["STACK"][-1]


def push_frame(stack: dict, frame: dict) -> None:
    stack["STACK"].append(frame)


def pop_frame(stack: dict) -> dict:
    return stack["STACK"].pop()


def validate_stack(stack: dict) -> None:
    """Check the envelope and the current address before routing."""
    if (
        not isinstance(stack, dict)
        or stack.get("TYPE") != "MOBILE-STACK"
        or not isinstance(stack.get("REGISTERS"), dict)
    ):
        raise ValueError("Invalid mobile stack envelope.")
    if not isinstance(stack.get("STACK"), list) or not stack["STACK"]:
        raise ValueError("A submitted mobile stack must contain a frame.")
    frame = top_frame(stack)
    if not isinstance(frame, dict) or frame.keys() != {
        "TARGET-MACHINE", "TARGET-INSTANCE", "OPERATION", "PAYLOAD",
    }:
        raise ValueError("A mobile stack frame requires all four fields.")
    if not isinstance(frame["TARGET-MACHINE"], str):
        raise ValueError("A frame must name a target machine type.")
    instance = frame["TARGET-INSTANCE"]
    if instance is not None and not isinstance(instance, str):
        raise ValueError("A frame's instance identifier must be a string or None.")
    operation = frame["OPERATION"]
    if operation is not None and not isinstance(operation, str):
        raise ValueError("A frame's operation must be a string or None.")
