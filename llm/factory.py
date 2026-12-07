from llm.offline import OfflineLLM


def create_llm(name: str):
    """選模型的唯一入口：offline 或 openai。"""
    if name == "offline":
        return OfflineLLM()
    if name == "openai":
        from llm import openai_client

        return openai_client.build()
    raise ValueError(f"尚不支援的模型：{name}")
