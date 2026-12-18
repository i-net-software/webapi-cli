"""WebAPI CLI — Typer app entry point.

Provides commands to interact with any server exposing a Web API MCP endpoint
at ``/mcp``.  Typical workflow::

    $ webapi login
    $ webapi discover
    $ webapi call <tool> --params '{"key":"val"}'
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated, Optional
from urllib.parse import unquote

import typer

from .completions import tool_name_completer
from .config import Config
from .config import Profile
from .formatters import console
from .formatters import format_profiles
from .formatters import format_tool_detail
from .formatters import format_tool_list
from .formatters import format_tool_result
from .mcp_client import McpClient
from .mcp_client import McpError
from .rest_client import RestClient
from .rest_client import RestError
from .rest_client import attachment_description

app = typer.Typer(
    name="webapi",
    help="CLI client for the i-net Web API MCP endpoint.",
    no_args_is_help=True,
)

_pretty_opt = Annotated[
    bool,
    typer.Option("--pretty-print", help="Output raw JSON."),
]

ServerURL = Annotated[
    Optional[str],
    typer.Option("--server", "-s", help="Override server URL for this command."),
]

ParamsOpt = Annotated[
    Optional[str],
    typer.Option("--params", "-p", help='JSON object for query/path parameters.'),
]

BodyOpt = Annotated[
    Optional[str],
    typer.Option("--body", "-b", help="JSON object/string for the request body."),
]

ProfileOpt = Annotated[
    Optional[str],
    typer.Option("--profile", "-P", help="Use this profile for this command (overrides the active profile)."),
]


# ------------------------------------------------------------------
# Helper – get a ready-to-use MCP client
# ------------------------------------------------------------------

def _get_config(profile: str | None = None) -> Config:
    cfg = Config.load()
    key = profile or cfg.current_profile
    if key is None:
        typer.echo(
            "No profile configured.\n"
            "Run [bold]webapi login[/bold] to connect to a server.",
            err=True,
        )
        raise typer.Exit(1)
    if cfg.get(key) is None:
        typer.echo(
            f"Profile '{key}' not found.\n"
            "Run [bold]webapi profiles[/bold] to list available profiles.",
            err=True,
        )
        raise typer.Exit(1)
    return cfg


def _make_client(cfg: Config, server: str | None = None, profile: str | None = None) -> McpClient:
    prof = cfg.get(profile)
    assert prof is not None
    url = server or prof.server_url
    if not url:
        typer.echo("No server URL configured.", err=True)
        raise typer.Exit(1)
    return McpClient(url, prof.bearer_token)


def _describe_tool(client: McpClient, tool: str, pretty_print: bool) -> None:
    """Fetch the tool definition and print its parameter schema.

    Used after a failed tool call to show expected parameters.
    """
    try:
        tools = client.list_tools()
    except Exception:
        return
    match = [t for t in tools if t.get("name") == tool]
    if not match:
        return
    console.print()
    console.print("[bold]Expected parameters:[/bold]")
    format_tool_detail(match[0], pretty_print=pretty_print)


def _describe_tool_after_close(
    cfg: Config, server: str | None, tool: str, pretty_print: bool, profile: str | None = None
) -> None:
    """Describe a tool using a fresh client (called after client is closed)."""
    try:
        c2 = _make_client(cfg, server, profile)
        c2.initialize()
        tools = c2.list_tools()
        c2.close()
    except Exception:
        return
    match = [t for t in tools if t.get("name") == tool]
    if not match:
        return
    console.print()
    console.print("[bold]Expected parameters:[/bold]")
    format_tool_detail(match[0], pretty_print=pretty_print)


# ------------------------------------------------------------------
# login
# ------------------------------------------------------------------

@app.command()
def login(
    server: Annotated[
        Optional[str],
        typer.Option("--server", "-s", help="Server base URL."),
    ] = None,
    token: Annotated[
        Optional[str],
        typer.Option("--token", "-t", help="Bearer token (omit for interactive prompt)."),
    ] = None,
    profile_name: Annotated[
        str,
        typer.Option("--profile", "-P", help="Profile name."),
    ] = "default",
    set_current: Annotated[
        bool,
        typer.Option("--set-current/--no-set-current", help="Make this the active profile."),
    ] = True,
) -> None:
    """Authenticate with a server and store credentials locally."""
    cfg = Config.load()

    # Interactive prompts
    if server is None:
        existing = cfg.get(profile_name)
        default_server = existing.server_url if existing else ""
        server = typer.prompt("Server URL", default=default_server or "https://server.example.com")

    if token is None:
        if profile_name in cfg.profiles and cfg.profiles[profile_name].bearer_token:
            existing_token = cfg.profiles[profile_name].bearer_token
            masked = existing_token[:8] + "..." if len(existing_token) > 8 else "***"
            use_existing = typer.confirm(f"Use existing Bearer token ({masked})?", default=True)
            if use_existing:
                token = existing_token
        if token is None:
            token = typer.prompt("Bearer token", hide_input=True)

    if not token:
        typer.echo("Bearer token is required.", err=True)
        raise typer.Exit(1)

    # Test connection
    console.print(f"Connecting to {server}...")
    client = McpClient(server, token)
    try:
        result = client.initialize()
    except McpError as exc:
        typer.echo(f"Connection failed: {exc}", err=True)
        raise typer.Exit(1)

    client.close()

    # Save profile
    profile = Profile(
        name=profile_name,
        server_url=server.rstrip("/"),
        bearer_token=token,
        default=set_current,
    )
    cfg.add(profile)
    if set_current:
        cfg.set_current(profile_name)
    cfg.save()

    server_name = result.get("serverInfo", {}).get("title", server)
    version = result.get("serverInfo", {}).get("version", "?")
    n_tools = len(result.get("capabilities", {}).get("tools", {}))

    console.print(f"\n[green]Authenticated![/green]")
    console.print(f"  Server:  {server_name} ({version})")
    console.print(f"  Profile: {profile_name}")

    # Show a quick tool count
    try:
        client = _make_client(cfg)
        client.initialize()
        tools = client.list_tools()
        client.close()
        console.print(f"  Tools:   {len(tools)} available")
    except Exception:
        pass

    if not set_current:
        cfg2 = Config.load()
        cfg2.set_current(profile_name)
        cfg2.save()
        console.print(f"\nRun [bold]webapi discover[/bold] to explore available tools.")


# ------------------------------------------------------------------
# logout
# ------------------------------------------------------------------

@app.command()
def logout(
    profile: ProfileOpt = None,
) -> None:
    """Destroy the remote session and clear stored credentials."""
    cfg = Config.load()
    key = profile or cfg.current_profile
    if key is None:
        typer.echo("No active profile.", err=True)
        raise typer.Exit(1)
    prof = cfg.get(key)
    if prof is None:
        typer.echo(f"Profile '{key}' not found.", err=True)
        raise typer.Exit(1)

    try:
        client = _make_client(cfg, profile=key)
        client.initialize()
        client.close()
    except Exception:
        pass

    prof.bearer_token = None
    cfg.add(prof)
    cfg.save()

    console.print(f"Logged out of profile [bold]{key}[/bold].")


# ------------------------------------------------------------------
# discover
# ------------------------------------------------------------------

@app.command()
def discover(
    pretty_print: _pretty_opt = False,
    server: ServerURL = None,
    profile: ProfileOpt = None,
    refresh: Annotated[
        bool,
        typer.Option("--refresh", "-f", help="Bypass cache and re-fetch tools."),
    ] = False,
) -> None:
    """List all available WebAPI tools on the server."""
    cfg = _get_config(profile)
    client = _make_client(cfg, server, profile)

    try:
        client.initialize()
        tools = client.list_tools(refresh=refresh)
    except McpError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1)
    finally:
        client.close()

    format_tool_list(tools, client.base_url, pretty_print=pretty_print)


# ------------------------------------------------------------------
# describe
# ------------------------------------------------------------------

@app.command()
def describe(
    tool: Annotated[
        str,
        typer.Argument(help="Tool name to describe.", autocompletion=tool_name_completer),
    ],
    pretty_print: _pretty_opt = False,
    server: ServerURL = None,
    profile: ProfileOpt = None,
) -> None:
    """Show the full parameter schema for a tool."""
    cfg = _get_config(profile)
    client = _make_client(cfg, server, profile)

    try:
        client.initialize()
        tools = client.list_tools()
    except McpError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1)
    finally:
        client.close()

    match = [t for t in tools if t.get("name") == tool]
    if not match:
        console.print(f"[red]Tool '{tool}' not found. Run [bold]webapi discover[/bold] to list tools.[/red]")
        raise typer.Exit(1)

    format_tool_detail(match[0], pretty_print=pretty_print)


# ------------------------------------------------------------------
# call
# ------------------------------------------------------------------

@app.command()
def call(
    tool: Annotated[
        str,
        typer.Argument(help="Tool name to invoke.", autocompletion=tool_name_completer),
    ],
    params: ParamsOpt = None,
    body: BodyOpt = None,
    pretty_print: _pretty_opt = False,
    server: ServerURL = None,
    profile: ProfileOpt = None,
) -> None:
    """Invoke an MCP tool (WebAPI endpoint)."""
    cfg = _get_config(profile)
    client = _make_client(cfg, server, profile)

    arguments: dict = {}

    if params:
        try:
            parsed = json.loads(params)
            if isinstance(parsed, dict):
                arguments.update(parsed)
            else:
                typer.echo("--params must be a JSON object (e.g. '{\"key\":\"val\"}')", err=True)
                raise typer.Exit(1)
        except json.JSONDecodeError as exc:
            typer.echo(f"Invalid JSON in --params: {exc}", err=True)
            raise typer.Exit(1)

    if body:
        try:
            parsed_body = json.loads(body)
        except json.JSONDecodeError:
            arguments["body"] = body
        else:
            arguments["body"] = parsed_body

    try:
        client.initialize()
        result = client.call_tool(tool, arguments)
    except McpError as exc:
        typer.echo(f"Tool call failed: {exc}", err=True)
        _describe_tool(client, tool, pretty_print)
        raise typer.Exit(1)
    finally:
        client.close()

    format_tool_result(result, pretty_print=pretty_print)

    if result.get("isError"):
        _describe_tool_after_close(cfg, server, tool, pretty_print, profile)


# ------------------------------------------------------------------
# download / upload (plain REST, for binary files and multipart)
# ------------------------------------------------------------------

def _make_rest_client(cfg: Config, server: str | None = None, profile: str | None = None) -> RestClient:
    prof = cfg.get(profile)
    assert prof is not None
    url = server or prof.server_url
    if not url:
        typer.echo("No server URL configured.", err=True)
        raise typer.Exit(1)
    return RestClient(url, prof.bearer_token)


@app.command()
def download(
    path: Annotated[
        str,
        typer.Argument(help="Web API path, e.g. an attachment URL such as Attachments/ticket/123/456/image.png."),
    ],
    output: Annotated[
        Optional[Path],
        typer.Option("--output", "-o", help="Target file; '-' writes to stdout. Default: the last path segment."),
    ] = None,
    force: Annotated[bool, typer.Option("--force", help="Overwrite an existing file.")] = False,
    server: ServerURL = None,
    profile: ProfileOpt = None,
) -> None:
    """Download a Web API resource byte for byte (binary-safe, unlike 'call')."""
    cfg = _get_config(profile)
    client = _make_rest_client(cfg, server, profile)
    try:
        result = client.download(path)
    except (RestError, ValueError) as exc:
        typer.echo(f"Download failed: {exc}", err=True)
        raise typer.Exit(1)

    if output is not None and str(output) == "-":
        sys.stdout.buffer.write(result.content)
        sys.stdout.buffer.flush()
        return
    target = output or Path(unquote(path.rstrip("/").rsplit("/", 1)[-1]) or "download")
    if target.exists() and not force:
        typer.echo(f"{target} exists. Pass --force to overwrite it.", err=True)
        raise typer.Exit(1)
    target.write_bytes(result.content)
    typer.echo(f"Saved {len(result.content)} bytes ({result.content_type or 'unknown type'}) to {target}", err=True)


@app.command()
def upload(
    path: Annotated[str, typer.Argument(help="Web API path, e.g. ticket/123/apply.")],
    json_data: Annotated[
        Optional[str],
        typer.Option("--json", "-j", help="JSON request data, sent as the multipart part 'json'."),
    ] = None,
    attach: Annotated[
        Optional[list[Path]],
        typer.Option(
            "--attach", "-a",
            help="File for a ticket action; sent as part attachment0, attachment1, ... and listed in the "
                 "JSON 'attachments' array. Repeatable.",
        ),
    ] = None,
    file: Annotated[
        Optional[list[str]],
        typer.Option("--file", "-f", help="Raw file part as NAME=PATH. Repeatable."),
    ] = None,
    method: Annotated[str, typer.Option("--method", help="HTTP method.")] = "POST",
    pretty_print: _pretty_opt = False,
    server: ServerURL = None,
    profile: ProfileOpt = None,
) -> None:
    """Send a multipart request with JSON data and files (e.g. attachments for a ticket action)."""
    data = None
    if json_data:
        try:
            data = json.loads(json_data)
        except json.JSONDecodeError as exc:
            typer.echo(f"Invalid JSON in --json: {exc}", err=True)
            raise typer.Exit(1)

    parts: list[tuple[str, Path]] = []
    for index, item in enumerate(attach or []):
        if not item.is_file():
            typer.echo(f"File not found: {item}", err=True)
            raise typer.Exit(1)
        if data is None:
            data = {}
        if not isinstance(data, dict):
            typer.echo("--attach needs --json to be a JSON object.", err=True)
            raise typer.Exit(1)
        data.setdefault("attachments", []).append(attachment_description(item))
        parts.append((f"attachment{index}", item))
    for item in file or []:
        name, sep, location = item.partition("=")
        if not sep or not name or not Path(location).is_file():
            typer.echo(f"--file needs NAME=PATH with an existing file: {item}", err=True)
            raise typer.Exit(1)
        parts.append((name, Path(location)))

    cfg = _get_config(profile)
    client = _make_rest_client(cfg, server, profile)
    try:
        response = client.upload(path, data, parts, method=method.upper())
    except (RestError, ValueError) as exc:
        typer.echo(f"Upload failed: {exc}", err=True)
        raise typer.Exit(1)

    try:
        body = response.json()
    except ValueError:
        typer.echo(response.text)
        return
    typer.echo(json.dumps(body, indent=2 if pretty_print else None, ensure_ascii=False))


# ------------------------------------------------------------------
# profiles
# ------------------------------------------------------------------

profiles_app = typer.Typer(help="Manage server profiles.")
app.add_typer(profiles_app, name="profiles")


@profiles_app.callback(invoke_without_command=True)
def profiles_callback(
    pretty_print: _pretty_opt = False,
) -> None:
    """List all configured profiles."""
    cfg = Config.load()
    format_profiles(cfg, pretty_print=pretty_print)


@profiles_app.command(name="use")
def profiles_use(
    name: Annotated[str, typer.Argument(help="Profile name to activate.")],
) -> None:
    """Switch the active profile."""
    cfg = Config.load()
    try:
        cfg.set_current(name)
    except KeyError:
        typer.echo(f"Profile '{name}' not found.", err=True)
        raise typer.Exit(1)
    cfg.save()
    console.print(f"Switched to profile [bold]{name}[/bold] ({cfg.profiles[name].server_url}).")


@profiles_app.command(name="remove")
def profiles_remove(
    name: Annotated[str, typer.Argument(help="Profile name to delete.")],
    force: Annotated[
        bool,
        typer.Option("--force", "-f", help="Skip confirmation prompt."),
    ] = False,
) -> None:
    """Remove a stored profile."""
    cfg = Config.load()
    if name not in cfg.profiles:
        typer.echo(f"Profile '{name}' not found.", err=True)
        raise typer.Exit(1)

    if not force:
        typer.confirm(f"Delete profile '{name}' ({cfg.profiles[name].server_url})?", abort=True)

    cfg.remove(name)
    cfg.save()
    typer.echo(
        f"Profile '{name}' removed."
        if cfg.current_profile != name
        else f"Profile '{name}' removed. Active profile is now [bold]{cfg.current_profile}[/bold]."
    )


# ------------------------------------------------------------------
# whoami
# ------------------------------------------------------------------

@app.command()
def whoami(
    server: ServerURL = None,
    profile: ProfileOpt = None,
) -> None:
    """Show the current session and server info."""
    cfg = _get_config(profile)
    key = profile or cfg.current_profile
    prof = cfg.get(key)
    assert prof is not None
    client = _make_client(cfg, server, profile)

    try:
        result = client.initialize()
        info = result.get("serverInfo", {})
        console.print(f"Profile:  [bold]{key}[/bold]")
        console.print(f"Server:   {prof.server_url}")
        console.print(f"App:      {info.get('title', '?')} ({info.get('version', '?')})")
        console.print(f"Protocol: {result.get('protocolVersion', '?')}")
    except McpError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1)
    finally:
        client.close()


# ------------------------------------------------------------------
# skill
# ------------------------------------------------------------------

@app.command()
def skill() -> None:
    """Output the AI agent skill file (skill.md)."""
    from pathlib import Path
    skill_path = Path(__file__).resolve().parent / "skill.md"
    if skill_path.exists():
        # Plain output: rich would wrap long lines and break the code examples.
        typer.echo(skill_path.read_text(encoding="utf-8"), nl=False)
    else:
        typer.echo("skill.md not found.", err=True)
        raise typer.Exit(1)


def main() -> None:
    """Entry point for ``python -m webapi_cli``."""
    app()


if __name__ == "__main__":
    main()
