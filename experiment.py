# /// script
# requires-python = ">=3.12"
# dependencies = ["mcp==2.4.1"]
# ///
"""Optional, local MCP tools for reproducing and comparing synthetic scenarios."""

import asyncio
from pathlib import Path
import sys
from typing import Annotated, Any, Literal

try:
    from mcp import Client, StdioServerParameters
    from mcp.server import MCPServer
    from mcp.types import ToolAnnotations
    from mcp.server.mcpserver.exceptions import ToolError
    from pydantic import Field
except ImportError:
    raise SystemExit("需要可选的 MCP SDK。可用 uv run experiment.py --check 验证。") from None

if __name__ == "__main__":
    sys.dont_write_bytecode = True

# Isolated Python (-I) excludes the script directory from the import path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from run import SCENARIOS, Rejected, replay

Case = Literal["teaching", "office", "lab", "reader", "training", "weather", "reports"]
Step = Annotated[str, Field(pattern=r"^[a-z_]{1,36}$")]
Steps = Annotated[list[Step], Field(max_length=64)]

server = MCPServer(
    "systems-in-practice",
    version="1.0.0",
    instructions=(
        "只模拟七个合成案例。先列出案例，再用每次返回的 actions 选择下一步。"
        "每次都传入从起点开始的完整动作序列。不得将结论当成真实系统的运行结果。"
    ),
    log_level="ERROR",
)
read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                            idempotentHint=True, openWorldHint=False)


def play(case: Case, steps: Steps) -> dict[str, Any]:
    try:
        return replay({"id": case, "events": steps})
    except Rejected:
        raise ToolError("请从空路径开始，只追加上一步 actions 中出现的 id。") from None


@server.tool(annotations=read_only, structured_output=True)
def list_cases() -> dict[str, Any]:
    """列出每个合成案例的编号、题目和起点动作。"""
    result = []
    for name, scenario in SCENARIOS.items():
        start = scenario([])
        result.append({"id": name, "title": start["title"], "actions": start["actions"]})
    return {"cases": result}


@server.tool(annotations=read_only, structured_output=True)
def replay_case(case: Case, steps: Steps) -> dict[str, Any]:
    """从起点重放。steps 为空数组可查看初始事实，返回的 actions 是下一步的合法选项。"""
    return play(case, steps)


@server.tool(annotations=read_only, structured_output=True)
def compare_paths(case: Case, first: Steps, second: Steps) -> dict[str, Any]:
    """在同一合成案例上独立重放两条路径，比较可见事实，分别保留最后一步。"""
    left, right = play(case, first), play(case, second)
    before = {pair["name"]: pair["value"] for pair in left["facts"]}
    after = {pair["name"]: pair["value"] for pair in right["facts"]}
    differences = []
    for name in sorted(before.keys() | after.keys()):
        if before.get(name) != after.get(name):
            differences.append({"fact": name, "first": before.get(name), "second": after.get(name)})
    return {
        "first": {"state": left["state"], "last": left["timeline"][-1]},
        "second": {"state": right["state"], "last": right["timeline"][-1]},
        "changedFacts": differences,
        "scope": "仅对比当前两屏可见的事实。没有差异也不能推断内部状态完全相同。",
    }


async def check() -> None:
    """Drive the actual stdio server through an SDK client, without an LLM or API key."""
    process = StdioServerParameters(
        command=sys.executable, args=["-I", "-B", str(Path(__file__).resolve())]
    )
    async with Client(process, read_timeout_seconds=45) as client:
        async def call(name, **params):
            result = await client.call_tool(name, params)
            raw = result.model_dump(by_alias=True)
            if raw.get("isError") or not raw.get("structuredContent"):
                raise RuntimeError("工具未返回预期的结构化结果。")
            return raw["structuredContent"]

        tools = (await client.list_tools()).tools
        if {item.name for item in tools} != {"list_cases", "replay_case", "compare_paths"}:
            raise RuntimeError("未找到三个示例工具。")
        catalog = (await call("list_cases"))["cases"]
        if [row["id"] for row in catalog] != list(SCENARIOS):
            raise RuntimeError("案例清单与命令行不符。")
        for row in catalog:
            name = row["id"]
            steps = [row["actions"][0]["id"]]
            result = await call("replay_case", case=name, steps=steps)
            if result != SCENARIOS[name](steps):
                raise RuntimeError(f"{name} 的协议结果与直接调用不符。")
        path = ["prepare", "lose", "retry"]
        same = await call("compare_paths", case="office", first=path, second=path + ["retry"])
        if same["changedFacts"] or same["first"]["last"] == same["second"]["last"]:
            raise RuntimeError("同号重试的对照未通过。")
        diff = await call("compare_paths", case="teaching", first=[], second=["missing"])
        if not diff["changedFacts"] or diff["second"]["state"] != "待教师复核":
            raise RuntimeError("未能区分空白和缺页。")
        invalid = await client.call_tool("replay_case", {"case": "office", "steps": ["guest", "prepare"]})
        if not invalid.model_dump(by_alias=True).get("isError"):
            raise RuntimeError("访客不应能执行登记操作。")
        if not invalid.content or "actions" not in invalid.content[0].text:
            raise RuntimeError("输入错误后应告知如何恢复。")
        print("OK - 3 tools, 7 cases, 2 comparisons and a rejected action")


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        asyncio.run(check())
    elif len(sys.argv) == 1:
        server.run(transport="stdio")
    else:
        raise SystemExit("运行 python experiment.py [--check]")
