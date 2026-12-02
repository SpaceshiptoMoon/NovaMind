"""NovaMind 引擎包：按引擎域分目录的可复用纯逻辑组件。

现存 7 引擎：document / eval / question_generation / rag / search / video_narrative / wiki。
（agent / deep_research / resume 已随 2026-11-15 工作台剥离删除。）
engines 层只抛中立异常、不持有 ORM session；宿主（features）按 R1/R4 直接 import 引擎类并注入具体客户端实例。
"""
