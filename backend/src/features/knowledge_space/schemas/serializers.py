"""知识库 schemas 共享序列化工具：状态枚举 → 整数（收敛四处同构实现）。"""


def serialize_status_int(value, *, default: int) -> int:
    """状态枚举序列化为整数。

    Args:
        value: 待序列化的状态值，可能是枚举、整数或 None。
        default: None 时的兜底整数（各域语义不同）。

    Returns:
        枚举取其 value；整数原样返回；None 兜底 default。
    """
    if hasattr(value, "value"):
        return value.value
    return int(value) if value is not None else default
