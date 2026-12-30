"""Helper commands.

    python -m resolver.cli check     # verify the configured LLM works, including tool calling
    python -m resolver.cli models    # list models available to your key
    python -m resolver.cli seed      # rebuild the sample service database and logs
    python -m resolver.cli make-admin <email>   # make a registered account an administrator
"""
import json
import os
import subprocess
import sys

from resolver import config


def check() -> None:
    s = config.settings
    print(f"provider={s.llm_provider} model={s.llm_model} base_url={s.llm_base_url} key={'set' if s.llm_api_key else 'MISSING'}", flush=True)
    _run_or_explain(_check)


def _run_or_explain(fn) -> None:
    """Setup problems are the common case here: explain them in one line instead of a traceback (exit code 1)."""
    import httpx
    from resolver.llm.base import LLMError, LLMNotConfigured
    try:
        fn()
    except LLMNotConfigured as e:
        sys.exit(f"Not configured: {e}")
    except LLMError as e:
        sys.exit(f"The provider rejected the request: {e}")
    except httpx.HTTPStatusError as e:
        sys.exit(f"The provider answered HTTP {e.response.status_code} for {e.request.url}. Check the key and LLM_BASE_URL.")
    except httpx.HTTPError as e:
        sys.exit(f"Could not reach the provider ({type(e).__name__}: {e}). Check the network and LLM_BASE_URL.")


def _check() -> None:
    from resolver.llm import get_llm

    client = get_llm()
    tools = [{"type": "function", "function": {"name": "get_weather", "description": "Get weather for a city",
                                               "parameters": {"type": "object", "properties": {"city": {"type": "string"}},
                                                              "required": ["city"]}}}]
    msgs = [{"role": "user", "content": "What's the weather in Pune? Use the tool."}]
    r = client.chat(msgs, tools)
    print(f"1) tool call: {[(c.name, c.arguments) for c in r.tool_calls]}  ({r.latency_ms} ms, {r.prompt_tokens}+{r.completion_tokens} tokens)")
    if not r.tool_calls:
        sys.exit("The model did not call the tool. Pick a model with function-calling support (see README).")
    msgs.append(r.assistant_message)
    for c in r.tool_calls:
        msgs.append({"role": "tool", "tool_call_id": c.id, "name": c.name, "content": json.dumps({"temp_c": 31, "sky": "clear"})})
    r2 = client.chat(msgs, tools)
    print(f"2) final answer after tool result: {r2.content!r}")
    print("OK: the provider supports the multi-step tool calling the agent needs.")


def models() -> None:
    def _list() -> None:
        from resolver.llm.openai_compat import OpenAICompatClient
        for m in OpenAICompatClient.shared(config.settings).list_models():
            print(m)
    _run_or_explain(_list)


def seed() -> None:
    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}  # the script needs no keys
    subprocess.run([sys.executable, str(config.settings.sandbox_source / "seed.py")], check=True, env=env)


def make_admin() -> None:
    """`python -m resolver.cli make-admin <email>`: give a registered account the admin role (the first administrator)."""
    if len(sys.argv) < 3:
        sys.exit("usage: python -m resolver.cli make-admin <email of a registered account>")
    from resolver import accounts, db
    db.init_db()
    try:
        print(f"{accounts.make_admin(sys.argv[2])} is now an administrator")
    except ValueError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    {"check": check, "models": models, "seed": seed, "make-admin": make_admin}.get(sys.argv[1] if len(sys.argv) > 1 else "check", check)()
