"""Call the floorplan MCP server over stdio, like Claude does. Usage: mcp_call.py calls.json
calls.json is a list of [tool_name, {args}]. Each call's text result is printed."""
import asyncio, json, os, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main(calls):
    params = StdioServerParameters(command=sys.executable, args=["-m", "floorplan.server"], env=dict(os.environ))
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            init = await s.initialize()
            tools = await s.list_tools()
            print(f"server {init.server_info.name}: {len(tools.tools)} tools: {', '.join(t.name for t in tools.tools)}")
            for name, args in calls:
                res = await s.call_tool(name, args)
                for c in res.content:
                    if c.type == "text":
                        print(f"--- {name} {json.dumps(args)}{' ERROR' if res.is_error else ''}\n{c.text}")
                    elif c.type == "image":
                        print(f"--- {name}: image ({c.mime_type}, {len(c.data)} b64 chars)")

asyncio.run(main(json.load(open(sys.argv[1], encoding="utf-8"))))
