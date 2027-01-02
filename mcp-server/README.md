# Sol Index MCP server

Ask about Mars rover photos in plain words, inside Claude.

[MCP (Model Context Protocol)](https://modelcontextprotocol.io) lets an AI assistant call small tools.
This server gives Claude five tools for the [Sol Index](https://solindex.net) API: list the rovers,
search photos, open one photo, make a sol report, and count photos. The server runs on your computer,
only reads data, and needs no API key.

This is an unofficial project. It is not affiliated with or endorsed by NASA or JPL.

## Install

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and git.

**Claude Code** (one command):

```bash
claude mcp add --scope user solindex -- uvx --from "git+https://github.com/Berezozol/mars-rover-api@mcp-v0.1.0#subdirectory=mcp-server" solindex-mcp
```

**Claude Desktop:** add this to your `claude_desktop_config.json` file, then restart Claude Desktop:

```json
{
  "mcpServers": {
    "solindex": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/Berezozol/mars-rover-api@mcp-v0.1.0#subdirectory=mcp-server",
        "solindex-mcp"
      ]
    }
  }
}
```

**Check the install:** run `claude mcp list` (it should show `solindex`). In Claude Code, type `/mcp`
to see the server and its tools.

**Update:** the command names a fixed version (`mcp-v0.1.0`), so nothing changes on your computer by itself.
To move to a newer version, remove the server and add it again with the new version in the command.

**Remove:** `claude mcp remove --scope user solindex`. In Claude Desktop, delete the `solindex` block from the config.

## Example questions

- "Show me the latest Perseverance photos."
- "Compare the number of Curiosity Navcam photos on sols 1000 and 1001."
- "Make a report for Curiosity sol 1000, with the weather."

## Tools

| Tool | What it does |
|---|---|
| `list_rovers` | Rovers with status, landing date, latest sol and date, photo count, and camera groups |
| `search_photos` | Find photos by rover, camera, sol or Earth date; sorted, up to 25 per call, with paging |
| `get_photo` | One photo by ID: capture time, image links, size, and stop |
| `sol_report` | For one rover and sol: photo counts per camera, and weather and radiation where available |
| `photo_stats` | Photo totals grouped by rover, camera, year, or month |

## Limits

- Sol Index limits apply to your own IP address: 60 requests per minute, 2000 per hour, and 4 at the same time.
- `search_photos` returns at most 25 photos per call. Use `page` to get more.
- You cannot search by what a photo shows. Search works on rover, camera, sol, and date.
- Weather and radiation data exist only for some rovers: radiation for Curiosity, weather for Curiosity
  and Perseverance. They arrive months after the sol, so the newest sols often have none. `null` means
  "no data", not zero.
- The server returns links and text, not the pictures themselves.
- Counts by date differ slightly between tools: `photo_stats` uses the start date of the sol,
  `search_photos` uses the date of each photo.
- If the API is busy or rate-limits you, the tool reports the wait time. It does not retry by itself.

## Privacy

- The server sends only the search parameters that Claude picks (rover, camera, sol, dates, photo ID)
  to `https://api.solindex.net`, as ordinary HTTPS requests. Your question text is not sent to Sol Index.
- Sol Index sees your IP address, as with any web request. No API key is sent or stored.
- If your system sets a proxy (`HTTPS_PROXY`), requests to Sol Index go through it.
- To use another server (for example, a local one for development), set `SOLINDEX_BASE_URL`, such as
  `http://127.0.0.1:8000`. In Claude Desktop, put it in the `env` block of the config. Only `https://`
  and `http://` addresses on `127.0.0.1` or `localhost` are accepted; the server does not follow redirects
  to other hosts.

## Credit and license

Every photo has a `credit` field with the author of the image. Show it whenever you show a photo.

This server is part of the [mars-rover-api](../README.md) repository and uses the same license:
GNU Affero General Public License v3.0 (see [LICENSE](LICENSE)).
