"""自迭代素材来源（#55 先放占位，#56 写实现）。

约定接口：sections(conn, since, since_iso) -> list[(优先级, 文字, 单节上限)]
- selfiter.collect_material 调用它，把返回的节并进素材；这里出任何异常，调用方都吞掉记日志，不影响日报。
- 优先级数字越小越先保留（0 用户原话 … 6 其余明细），和 selfiter.assemble 一致。
- #56 合回时以它的函数体为准；这个占位只保证接口存在、返回空列表。
"""


def sections(conn, since, since_iso):
    return []
