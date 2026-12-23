"""为动态调度实验读取项目方舟配置。"""

import os
from pathlib import Path
from urllib.parse import urlsplit


def open_ark_client():
    from dotenv import dotenv_values
    from openai import OpenAI

    file_values = dotenv_values(Path(__file__).resolve().parents[1] / ".env")
    keys = ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL_ID")
    settings = {key: (os.environ.get(key, file_values.get(key)) or "").strip() for key in keys}
    missing = [key for key in keys if not settings[key]]
    if missing:
        raise ValueError("请配置 " + "、".join(missing))
    base_url = settings["LLM_BASE_URL"].rstrip("/")
    url = urlsplit(base_url)
    if url.scheme != "https" or not url.hostname or url.path.endswith("/responses"):
        raise ValueError("LLM_BASE_URL 应为 HTTPS API 基础地址，例如方舟的 /api/v3。")
    client = OpenAI(api_key=settings["LLM_API_KEY"], base_url=base_url, timeout=25.0, max_retries=0)
    return client, settings["LLM_MODEL_ID"]
