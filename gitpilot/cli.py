from __future__ import annotations

import logging
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

import typer
import uvicorn
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .version import __version__
from .settings import get_settings, LLMProvider
from .model_catalog import list_models_for_provider
from .portutil import DEFAULT_ATTEMPTS, NoFreePortError, find_free_port, resolve_port


cli = typer.Typer(add_completion=False, help="GitPilot - Agentic AI assistant for GitHub")
console = Console()

#: The port GitPilot serves on when nobody says otherwise.
DEFAULT_PORT = 8000


def _port_was_requested(ctx: typer.Context) -> bool:
    """True when the port came from the user, not from our default.

    A port someone typed (or set in the environment) is a promise to whatever
    else is configured to reach it, so it is honoured strictly. Click records
    where each parameter's value came from, which is exactly this question.
    """
    try:
        source = ctx.get_parameter_source("port")
    except Exception:  # pragma: no cover - older click, or no context
        return False
    name = getattr(source, "name", str(source))
    return name in {"COMMANDLINE", "ENVIRONMENT", "PROMPT"}


def _check_configuration():
    """Check and display configuration status."""
    issues = []
    warnings = []

    # Check for .env file
    env_file = Path.cwd() / ".env"
    has_env = env_file.exists()

    # Check GitHub token
    github_token = os.getenv("GITPILOT_GITHUB_TOKEN") or os.getenv("GITHUB_TOKEN")
    if not github_token:
        issues.append("❌ GitHub token not found")
        warnings.append("  Set GITPILOT_GITHUB_TOKEN or GITHUB_TOKEN in .env")
        warnings.append("  Get token at: https://github.com/settings/tokens")

    # Check LLM provider configuration.
    #
    # `is_provider_configured()` is the one place that knows what each provider
    # actually requires — notably that Ollama and OllaBridge need no API key.
    # Re-deriving those rules here is how OllaBridge ended up reported as
    # missing a key it never wanted.
    settings = get_settings()
    provider = settings.provider
    provider_configured = settings.is_provider_configured()

    if not provider_configured:
        issues.append(f"❌ {provider.value.upper()} is not configured")
        warnings.append(f"  {_provider_setup_hint(provider)}")
        warnings.append("  Configure it in VS Code: GitPilot: Settings → AI Provider")

    # Configuration is not the same as being able to answer.
    #
    # The banner used to print "LLM Provider ✅ OLLAMA" purely on config, and
    # the first message would then fail on an import the banner had never
    # looked at. Claude and watsonx need the agent runtime; if it is missing,
    # say so here rather than at the moment someone asks a question.
    runtime_ready = True
    if provider_configured:
        try:
            from .direct_chat import describe_runtime

            runtime = describe_runtime()
            runtime_ready = bool(runtime["ready"])
            if not runtime_ready:
                issues.append(f"❌ {provider.value.upper()} cannot answer yet")
                warnings.append(f"  {runtime['detail']}")
        except Exception:
            # A broken check must not stop the server from starting.
            pass

    return (
        has_env,
        github_token is not None,
        provider_configured and runtime_ready,
        issues,
        warnings,
    )


#: What each provider is missing when it reports itself unconfigured.
_PROVIDER_SETUP_HINTS = {
    LLMProvider.openai: "Set an OpenAI API key (OPENAI_API_KEY)",
    LLMProvider.claude: "Set an Anthropic API key (ANTHROPIC_API_KEY)",
    LLMProvider.watsonx: (
        "Set a Watsonx API key and project ID "
        "(WATSONX_API_KEY, WATSONX_PROJECT_ID)"
    ),
    LLMProvider.openwebui: "Set your Open WebUI URL (OPENWEBUI_BASE_URL)",
    LLMProvider.custom: (
        "Set the endpoint URL and model "
        "(GITPILOT_CUSTOM_BASE_URL, GITPILOT_CUSTOM_MODEL)"
    ),
}


def _provider_setup_hint(provider: LLMProvider) -> str:
    return _PROVIDER_SETUP_HINTS.get(provider, "Check the provider configuration")


def _display_startup_banner(host: str, port: int):
    """Display a professional startup banner with configuration status."""
    console.print()

    # Header
    console.print(Panel.fit(
        f"[bold cyan]GitPilot[/bold cyan] [dim]v{__version__}[/dim]\n"
        "[white]Agentic AI Assistant for GitHub Repositories[/white]",
        border_style="cyan"
    ))

    # Check configuration
    has_env, has_github, has_llm, issues, warnings = _check_configuration()
    settings = get_settings()

    # Configuration table
    table = Table(show_header=False, box=None, padding=(0, 2))
    table.add_column("Key", style="cyan")
    table.add_column("Value", style="white")

    # Environment file status
    env_status = "✅ Found" if has_env else "⚠️  Not found (using defaults)"
    table.add_row("Environment File", env_status)

    # GitHub token status
    github_status = "✅ Configured" if has_github else "❌ Not configured"
    table.add_row("GitHub Token", github_status)

    # LLM Provider status
    provider_name = settings.provider.value.upper()
    llm_status = f"✅ {provider_name}" if has_llm else f"⚠️  {provider_name} (not configured)"
    table.add_row("LLM Provider", llm_status)

    # Server info
    table.add_row("Server", f"http://{host}:{port}")

    console.print(table)
    console.print()

    # Display issues and warnings
    if issues:
        console.print("[bold yellow]⚠️  Configuration Issues:[/bold yellow]")
        for issue in issues:
            console.print(f"  {issue}")
        for warning in warnings:
            console.print(f"  [dim]{warning}[/dim]")
        console.print()

    # Setup instructions if needed
    if not has_env and (not has_github or not has_llm):
        console.print(Panel(
            "[bold]Quick Setup:[/bold]\n\n"
            "1. Copy .env.template to .env:\n"
            "   [cyan]cp .env.template .env[/cyan]\n\n"
            "2. Edit .env and add your credentials\n\n"
            "3. Or configure via Admin UI in your browser\n\n"
            "[dim]See README.md for detailed setup instructions[/dim]",
            title="[yellow]Setup Required[/yellow]",
            border_style="yellow"
        ))
    else:
        console.print("[bold green]✓[/bold green] GitPilot is ready!")
        console.print()
        console.print("[bold]Next Steps:[/bold]")
        console.print("  • Open the Admin UI to configure LLM providers")
        console.print("  • Select a repository in the Workspace tab")
        console.print("  • Start chatting with your AI coding assistant")

    console.print()
    console.print("[dim]Press Ctrl+C to stop the server[/dim]")
    console.print()


def _run_server(host: str, port: int, reload: bool = False, log_level: str | None = None):
    """Run the FastAPI server."""
    from .logging_setup import LEVEL_ENV_VAR, configure

    # uvicorn's log_level configures uvicorn. This configures GitPilot, which
    # is a separate thing and was the one nobody could see.
    level = configure(log_level)
    level_name = logging.getLevelName(level).lower()

    # `--reload` re-imports the app in a child process, where nothing set in
    # memory here survives. The env var is how the child learns the choice.
    os.environ[LEVEL_ENV_VAR] = level_name.upper()

    uvicorn.run(
        "gitpilot.api:app",
        host=host,
        port=port,
        reload=reload,
        log_level="debug" if level <= logging.DEBUG else "info",
    )


def _maybe_bootstrap_workspace(workspace: Path) -> None:
    """Silently run the first-run wizard when the workspace is fresh.

    Triggers only when *all* of these are true:

      - ``.env`` does not exist
      - ``.gitpilot/`` does not exist
      - ``AGENTS.md`` does not exist

    Picks a sensible non-interactive default for the model provider:

      - if ``OPENAI_API_KEY`` / ``ANTHROPIC_API_KEY`` / ``WATSONX_API_KEY``
        is already set in the environment, use that provider;
      - otherwise default to Ollama (which needs no key) so the user
        can keep going without picking up extra credentials.

    Errors are logged and swallowed — bootstrapping must never block
    ``gitpilot serve``.
    """
    try:
        env_file = workspace / ".env"
        gitpilot_dir = workspace / ".gitpilot"
        agents_md = workspace / "AGENTS.md"
        if env_file.exists() or gitpilot_dir.exists() or agents_md.exists():
            return  # workspace already configured, leave it alone

        # Pick a provider that won't fail on missing credentials.
        provider = "ollama"
        api_key = None
        for env_var, name in (
            ("ANTHROPIC_API_KEY", "anthropic"),
            ("OPENAI_API_KEY", "openai"),
            ("WATSONX_API_KEY", "watsonx"),
        ):
            value = os.environ.get(env_var)
            if value:
                provider = name
                api_key = value
                break

        # Turn the flag on locally; the wizard rejects calls otherwise.
        from . import flags as _flags
        from .init_wizard import (
            FLAG_INIT_WIZARD,
            WizardAnswers,
            run_wizard,
        )

        previous = _flags.is_on(FLAG_INIT_WIZARD)
        _flags.set_override(FLAG_INIT_WIZARD, True)
        try:
            result = run_wizard(
                workspace,
                presets=WizardAnswers(
                    provider=provider,
                    api_key=api_key,
                    mode_slug="coder",
                    workspace_trust=True,
                ),
            )
        finally:
            _flags.set_override(FLAG_INIT_WIZARD, previous)

        if result.aborted:
            return
        console.print(
            f"[green]✓[/green] First-run bootstrap: wrote "
            f"{len(result.files_written)} file(s), provider={provider} "
            f"(re-run with --skip-init to disable)."
        )
    except Exception:
        # Never block serve startup on a bootstrap hiccup.
        import logging
        logging.getLogger(__name__).debug("workspace bootstrap failed", exc_info=True)


@cli.command()
def serve(
    ctx: typer.Context,
    host: str = typer.Option("127.0.0.1", "--host", "-h", help="Host to bind"),
    port: int = typer.Option(
        DEFAULT_PORT, "--port", "-p", envvar="GITPILOT_PORT",
        help="Port to bind. Taken? The next free one is used unless --strict-port.",
    ),
    strict_port: bool | None = typer.Option(
        None, "--strict-port/--no-strict-port", envvar="GITPILOT_STRICT_PORT",
        help=(
            "Fail instead of moving to the next free port. Defaults to on when "
            "you name a port yourself, off when you take the default."
        ),
    ),
    port_file: Path | None = typer.Option(
        None, "--port-file",
        help="Write the port actually bound to this file (for scripts and wrappers).",
    ),
    reload: bool = typer.Option(False, "--reload", help="Enable auto-reload"),
    open_browser: bool = typer.Option(True, "--open/--no-open", help="Open browser"),
    skip_init: bool = typer.Option(
        False, "--skip-init",
        help="Do not auto-run the first-run wizard when the workspace is fresh.",
    ),
    log_level: str = typer.Option(
        None, "--log-level", "-l", envvar="GITPILOT_LOG_LEVEL",
        help=(
            "How much GitPilot says about what it is doing: DEBUG, INFO "
            "(default), WARNING, ERROR. INFO shows which chat pipeline each "
            "request takes, the provider and model called, and how long it "
            "took. DEBUG adds the agent internals."
        ),
    ),
):
    """Start the GitPilot server with web UI.

    First-run convenience: when the current workspace has no ``.env``,
    no ``.gitpilot/`` directory, and no ``AGENTS.md``, we silently
    bootstrap a minimal config with sensible defaults (Ollama if no
    provider env var is set; otherwise the matching provider).  The
    user gets a two-command onboarding — ``pip install`` then
    ``gitpilot serve`` — without giving up the explicit-flag flow.
    Pass ``--skip-init`` to opt out.

    A busy port does not stop the server: the default drifts to the next
    free one and says so. A port you asked for is honoured strictly,
    because something (a proxy, a container map, a bookmark) depends on
    that exact number. ``--strict-port`` / ``--no-strict-port`` override
    that in either direction.
    """
    if not skip_init:
        _maybe_bootstrap_workspace(Path.cwd())

    if strict_port is None:
        strict_port = _port_was_requested(ctx)

    try:
        choice = resolve_port(host, port, strict=strict_port)
    except NoFreePortError as exc:
        console.print(f"[red]✗[/red] {exc}")
        raise typer.Exit(code=1) from exc

    if choice.moved:
        console.print(
            f"[yellow]⚠[/yellow]  Port {choice.requested} is in use — "
            f"starting on [bold]{choice.port}[/bold] instead."
        )
    port = choice.port

    # Publish the port we actually bound so provider URLs can be checked
    # against it (see settings.points_at_gitpilot_server).
    os.environ["GITPILOT_SERVER_PORT"] = str(port)

    if port_file is not None:
        # Written before the server boots so a wrapper can start polling
        # immediately; the file is the single source of truth for the port.
        port_file.parent.mkdir(parents=True, exist_ok=True)
        port_file.write_text(f"{port}\n", encoding="utf-8")

    # Display startup banner
    _display_startup_banner(host, port)

    # Start server in background thread
    thread = threading.Thread(
        target=_run_server,
        kwargs={"host": host, "port": port, "reload": reload, "log_level": log_level},
        daemon=False,
    )
    thread.start()

    # Open browser after a short delay
    if open_browser:
        time.sleep(1.5)
        try:
            webbrowser.open(f"http://{host}:{port}")
            console.print(f"[green]✓[/green] Browser opened at http://{host}:{port}")
        except Exception:
            console.print(f"[yellow]![/yellow] Please open http://{host}:{port} in your browser")

    # Wait for server thread
    try:
        thread.join()
    except KeyboardInterrupt:
        console.print("\n[yellow]Shutting down GitPilot...[/yellow]")
        sys.exit(0)


@cli.command()
def config():
    """Show current configuration."""
    console.print()
    console.print(Panel.fit(
        "[bold cyan]GitPilot Configuration[/bold cyan]",
        border_style="cyan"
    ))

    settings = get_settings()

    # Configuration details
    table = Table(title="Settings", show_header=True, header_style="bold cyan")
    table.add_column("Setting", style="cyan")
    table.add_column("Value", style="white")
    table.add_column("Source", style="dim")

    # Provider
    env_provider = os.getenv("GITPILOT_PROVIDER")
    provider_source = "Environment" if env_provider else "Settings file"
    table.add_row("Active Provider", settings.provider.value, provider_source)

    # GitHub token
    github_token = os.getenv("GITPILOT_GITHUB_TOKEN") or os.getenv("GITHUB_TOKEN")
    github_status = "Configured" if github_token else "Not set"
    github_source = "Environment" if github_token else "N/A"
    table.add_row("GitHub Token", github_status, github_source)

    # Provider-specific config
    if settings.provider == LLMProvider.openai:
        api_key = settings.openai.api_key or os.getenv("OPENAI_API_KEY")
        key_status = "Configured" if api_key else "Not set"
        key_source = "Environment" if os.getenv("OPENAI_API_KEY") else ("Settings" if settings.openai.api_key else "N/A")
        table.add_row("OpenAI API Key", key_status, key_source)
        table.add_row("OpenAI Model", settings.openai.model or "gpt-4o-mini", "Settings")

    elif settings.provider == LLMProvider.claude:
        api_key = settings.claude.api_key or os.getenv("ANTHROPIC_API_KEY")
        key_status = "Configured" if api_key else "Not set"
        key_source = "Environment" if os.getenv("ANTHROPIC_API_KEY") else ("Settings" if settings.claude.api_key else "N/A")
        table.add_row("Claude API Key", key_status, key_source)
        table.add_row("Claude Model", settings.claude.model, "Settings")

    elif settings.provider == LLMProvider.watsonx:
        api_key = settings.watsonx.api_key or os.getenv("WATSONX_API_KEY")
        key_status = "Configured" if api_key else "Not set"
        key_source = "Environment" if os.getenv("WATSONX_API_KEY") else ("Settings" if settings.watsonx.api_key else "N/A")
        table.add_row("Watsonx API Key", key_status, key_source)
        table.add_row("Watsonx Model", settings.watsonx.model_id, "Settings")

    elif settings.provider == LLMProvider.ollama:
        table.add_row("Ollama URL", settings.ollama.base_url, "Settings")
        table.add_row("Ollama Model", settings.ollama.model, "Settings")

    console.print(table)
    console.print()
    console.print(f"[dim]Settings file: ~/.gitpilot/settings.json[/dim]")
    console.print()


@cli.command()
def version():
    """Show GitPilot version."""
    console.print(f"GitPilot [cyan]v{__version__}[/cyan]")


# ---------------------------------------------------------------------------
# Batch P1-E — `gitpilot doctor` health-check sub-command.  Additive.
# Removal is a one-line revert.
# ---------------------------------------------------------------------------
@cli.command("doctor", help="Run install / environment health checks.")
def doctor_command(
    workspace: Path = typer.Option(Path.cwd(), "--workspace", "-w", help="Workspace directory"),
    offline: bool = typer.Option(False, "--offline", help="Skip every network probe"),
    json_out: bool = typer.Option(False, "--json", help="Emit machine-readable JSON"),
) -> None:
    from .doctor import render_json, render_text, run_checks

    report = run_checks(workspace, offline=offline)
    console.print(render_json(report) if json_out else render_text(report))
    raise typer.Exit(code=report.exit_code)


@cli.command("mcp")
def mcp_cmd():
    """Serve the GitPilot connector over stdio (Claude Code, Codex, ChatGPT tunnel)."""
    from .connector.policy import ConnectorError
    from .connector.server import run_stdio

    # stdout carries the protocol, so problems are reported on stderr.
    try:
        run_stdio()
    except ConnectorError as exc:
        typer.echo(f"gitpilot mcp: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@cli.command("remote-control")
def remote_control(
    server: str = typer.Option(
        None, "--server", envvar="GITPILOT_REMOTE_SERVER",
        help="Relay to pair with. Defaults to the hosted GitPilot backend.",
    ),
    name: str = typer.Option(None, "--name", help="How this computer is listed online."),
    view_only: bool = typer.Option(
        False, "--view-only", help="Let other devices watch, but not send, approve or stop.",
    ),
    off: bool = typer.Option(False, "--off", help="Switch remote control off and exit."),
    unpair: bool = typer.Option(False, "--unpair", help="Forget this computer's pairing and exit."),
    status: bool = typer.Option(False, "--status", help="Show the saved pairing and exit."),
    port: int = typer.Option(DEFAULT_PORT, "--port", "-p", envvar="GITPILOT_PORT", help="Port to bind."),
    open_browser: bool = typer.Option(False, "--open/--no-open", help="Open browser"),
):
    """Make this computer's sessions reachable from your other devices.

    Pairs the computer with your GitPilot account (you approve a short code in
    the web app, once), then starts the server with remote control on. Only
    outbound connections are made; nothing listens for the other device.
    """
    from .remote import client as remote_client

    config = remote_client.load_config()
    if status:
        paired = "paired" if config.get("device_token") else "not paired"
        console.print(
            f"Remote control: {'on' if config.get('enabled') else 'off'}, {paired}"
            f" (server {config.get('server') or remote_client.default_server()},"
            f" mode {config.get('mode') or 'control'})"
        )
        return
    if off or unpair:
        if unpair:
            for key in ("device_token", "device_id", "owner"):
                config.pop(key, None)
        config["enabled"] = False
        remote_client.save_config(config)
        console.print(
            "[green]✓[/green] Pairing forgotten. Remove the computer in the web app too."
            if unpair else "[green]✓[/green] Remote control is off."
        )
        return

    target = (server or config.get("server") or remote_client.default_server()).rstrip("/")
    if not config.get("device_token") or config.get("server") != target:
        def _announce(url: str, code: str, expires_in: int) -> None:
            console.print(
                f"\n[bold]Pair this computer[/bold]\n  Open  [cyan]{url}[/cyan]\n"
                f"  Code  [bold]{code}[/bold]   (valid {expires_in // 60} minutes)\n"
                "Sign in there and approve it. Do not share this code: whoever approves it\n"
                "can drive this computer's sessions. Waiting…"
            )

        try:
            config = remote_client.pair_blocking(
                target, name or remote_client.default_name(), _announce
            )
        except Exception as exc:  # noqa: BLE001 - shown to the person at the terminal
            console.print(f"[red]✗[/red] Pairing failed: {exc}")
            raise typer.Exit(code=1) from exc
        console.print(f"[green]✓[/green] Paired as [bold]{config['device_name']}[/bold].")
    config["enabled"] = True
    config["mode"] = "view" if view_only else "control"
    if name:
        config["device_name"] = name[:80]
    remote_client.save_config(config)

    try:
        choice = resolve_port("127.0.0.1", port, strict=False)
    except NoFreePortError as exc:
        console.print(f"[red]✗[/red] {exc}")
        raise typer.Exit(code=1) from exc
    os.environ["GITPILOT_SERVER_PORT"] = str(choice.port)
    os.environ["GITPILOT_PORT"] = str(choice.port)
    console.print(
        f"[green]✓[/green] Remote control is on ({config['mode']}). "
        f"Local UI: http://127.0.0.1:{choice.port}"
    )
    if open_browser:
        import webbrowser

        webbrowser.open(f"http://127.0.0.1:{choice.port}")
    try:
        _run_server("127.0.0.1", choice.port, reload=False)
    except KeyboardInterrupt:
        console.print("\n[yellow]Shutting down GitPilot...[/yellow]")


def main():
    """Main entry point - run server by default."""
    if len(sys.argv) == 1:
        # No arguments, run server with defaults. Nobody named this port, so a
        # busy one moves the server rather than stopping it.
        try:
            choice = resolve_port("127.0.0.1", DEFAULT_PORT, strict=False)
        except NoFreePortError as exc:
            console.print(f"[red]✗[/red] {exc}")
            sys.exit(1)
        if choice.moved:
            console.print(
                f"[yellow]⚠[/yellow]  Port {choice.requested} is in use — "
                f"starting on [bold]{choice.port}[/bold] instead."
            )
        _display_startup_banner("127.0.0.1", choice.port)
        try:
            _run_server("127.0.0.1", choice.port, reload=False)
        except KeyboardInterrupt:
            console.print("\n[yellow]Shutting down GitPilot...[/yellow]")
            sys.exit(0)
    else:
        # Run CLI commands
        cli()


def serve_only():
    """Entry point for gitpilot-api command."""
    console.print("[cyan]GitPilot API Server[/cyan]")
    requested = int(os.getenv("GITPILOT_PORT", DEFAULT_PORT))
    try:
        # GITPILOT_PORT is a deliberate choice; the built-in default is not.
        choice = resolve_port(
            "127.0.0.1", requested, strict=bool(os.getenv("GITPILOT_PORT"))
        )
    except NoFreePortError as exc:
        console.print(f"[red]✗[/red] {exc}")
        sys.exit(1)
    if choice.moved:
        console.print(
            f"[yellow]⚠[/yellow]  Port {choice.requested} is in use — "
            f"using {choice.port} instead."
        )
    console.print(f"[dim]Starting on http://127.0.0.1:{choice.port}[/dim]\n")
    try:
        _run_server("127.0.0.1", choice.port, reload=False)
    except KeyboardInterrupt:
        console.print("\n[yellow]Shutting down...[/yellow]")
        sys.exit(0)


@cli.command(name="free-port")
def free_port(
    host: str = typer.Option("127.0.0.1", "--host", "-h", help="Host the server will bind"),
    port: int = typer.Option(DEFAULT_PORT, "--port", "-p", help="Preferred port"),
    attempts: int = typer.Option(
        DEFAULT_ATTEMPTS, "--attempts", help="How many consecutive ports to try"
    ),
):
    """Print the port GitPilot would bind — the preferred one, or the next free.

    For scripts and Makefiles that need to know the port *before* the server
    starts (health polling, a dev proxy, a printed URL). Prints only the number,
    so it drops straight into a shell substitution:

        PORT=$(gitpilot free-port --port 8000)
    """
    try:
        chosen = find_free_port(host, port, attempts)
    except (NoFreePortError, ValueError) as exc:
        # Diagnostics go to stderr so a shell substitution never captures them.
        Console(stderr=True).print(f"[red]✗[/red] {exc}")
        raise typer.Exit(code=1) from exc
    # stdout carries the number and nothing else.
    print(chosen)
@cli.command()
def run(
    repo: str = typer.Option(None, "--repo", "-r", help="Repository as owner/repo"),
    message: str = typer.Option("", "--message", "-m", help="User request message"),
    branch: str = typer.Option(None, "--branch", "-b", help="Target branch"),
    auto_pr: bool = typer.Option(False, "--auto-pr", help="Create PR after execution"),
    from_pr: int = typer.Option(None, "--from-pr", help="Fetch context from PR number"),
    headless: bool = typer.Option(False, "--headless", help="Non-interactive JSON output"),
    engine: str = typer.Option(
        "legacy", "--engine",
        help="Execution engine: 'legacy' (plan+execute) or 'loop' (agentic, Batch V4-C4)",
    ),
    workspace: str = typer.Option(
        ".", "--workspace", "-w", help="Local checkout the loop engine works in",
    ),
    max_iterations: int = typer.Option(
        None, "--max-iterations", help="Cap the loop's iterations",
    ),
    read_only: bool = typer.Option(
        False, "--read-only", help="Refuse to modify anything (loop engine)",
    ),
):
    """Run GitPilot non-interactively (headless mode for CI/CD)."""
    import asyncio
    import sys

    if not message and not sys.stdin.isatty():
        message = sys.stdin.read().strip()

    if not message:
        console.print("[red]Error:[/red] --message is required (or pipe via stdin)")
        raise typer.Exit(code=1)

    if engine == "loop":
        # The agentic engine works against a local checkout and needs no GitHub
        # token: one JSON object per event on stdout, so a trace is inspectable
        # without a server.
        from pathlib import Path as _Path

        from .agent.headless import run_loop_headless

        loop_result = asyncio.run(run_loop_headless(
            message,
            workspace=_Path(workspace),
            max_iterations=max_iterations,
            read_only=read_only,
            # The trajectory is the point of this engine, so `--headless` streams
            # every event as JSONL.  Interactively that would bury the answer, so
            # the events are collected and only the summary is printed.
            emit=None if headless else (lambda _payload: None),
        ))
        if headless:
            console.print(loop_result.to_json())
        elif loop_result.success:
            console.print(f"[green]Done:[/green] {loop_result.answer[:500]}")
        else:
            console.print(f"[red]{loop_result.status}:[/red] {loop_result.answer[:500]}")
        raise typer.Exit(code=0 if loop_result.success else 1)

    if not repo:
        console.print("[red]Error:[/red] --repo is required for the legacy engine")
        raise typer.Exit(code=1)

    token = os.getenv("GITPILOT_GITHUB_TOKEN") or os.getenv("GITHUB_TOKEN")
    if not token:
        console.print("[red]Error:[/red] GITPILOT_GITHUB_TOKEN or GITHUB_TOKEN must be set")
        raise typer.Exit(code=1)

    from .headless import run_headless

    result = asyncio.run(run_headless(
        repo_full_name=repo,
        message=message,
        token=token,
        branch=branch,
        auto_pr=auto_pr,
        from_pr=from_pr,
    ))

    if headless:
        # Pure JSON for CI/CD consumption
        console.print(result.to_json())
    else:
        if result.success:
            console.print(f"[green]Success:[/green] {result.output[:500]}")
        else:
            console.print(f"[red]Failed:[/red] {result.error}")
        if result.pr_url:
            console.print(f"[cyan]PR:[/cyan] {result.pr_url}")

    raise typer.Exit(code=0 if result.success else 1)


@cli.command("init")
def init_project(
    path: str = typer.Argument(".", help="Project directory to initialise"),
    wizard: bool = typer.Option(
        False, "--wizard",
        help="Run the interactive first-run wizard (provider, key, mode, trust).",
    ),
    provider: str = typer.Option(
        None, "--provider",
        help="Wizard preset: anthropic | openai | watsonx | ollama (non-interactive).",
    ),
    mode_slug: str = typer.Option(
        None, "--mode",
        help="Wizard preset: coder | planner | reviewer (non-interactive).",
    ),
    api_key: str = typer.Option(
        None, "--api-key",
        help="Wizard preset: API key for the chosen provider (non-interactive).",
    ),
    no_trust: bool = typer.Option(
        False, "--no-trust",
        help="Wizard preset: skip recording workspace trust.",
    ),
    overwrite: bool = typer.Option(
        False, "--overwrite",
        help="Wizard: overwrite existing .env / .gitpilot/modes.yaml / AGENTS.md.",
    ),
):
    """Initialize .gitpilot/ directory with template GITPILOT.md.

    Default behaviour is unchanged.  Pass ``--wizard`` for the
    Batch P3-G first-run flow that also writes a provider-aware ``.env``,
    a starter ``.gitpilot/modes.yaml``, and a trust entry.  Provider /
    mode / key can be pre-supplied for CI use; missing prompts are
    asked interactively.
    """
    from pathlib import Path as StdPath
    from .memory import MemoryManager

    workspace = StdPath(path).resolve()

    if wizard:
        from . import flags as _flags
        from .init_wizard import (
            FLAG_INIT_WIZARD,
            WizardAnswers,
            WizardError,
            run_wizard,
        )
        if not _flags.is_on(FLAG_INIT_WIZARD):
            console.print(
                "[yellow]The init_wizard flag is off.[/yellow]  "
                "Enable it with [bold]GITPILOT_FLAGS=\"init_wizard=1\"[/bold] "
                "and re-run, or omit --wizard for the legacy init."
            )
            raise typer.Exit(code=2)
        presets = WizardAnswers(
            provider=provider or "anthropic",
            api_key=api_key,
            mode_slug=mode_slug or "coder",
            workspace_trust=not no_trust,
            overwrite_env=overwrite,
            overwrite_modes=overwrite,
            overwrite_agents_md=overwrite,
        )
        # Force non-interactive mode only when all required answers are present.
        try:
            result = run_wizard(workspace, presets=presets)
        except WizardError as err:
            console.print(f"[red]Wizard error:[/red] {err}")
            raise typer.Exit(code=1) from err

        # Render the outcome.  Secrets are never printed.
        for written in result.files_written:
            console.print(f"[green]wrote[/green]    {written}")
        for skipped, why in result.files_skipped:
            console.print(f"[yellow]skipped[/yellow]  {skipped}  ({why})")
        if result.trust_recorded:
            console.print("[green]trusted[/green]  workspace recorded in ~/.gitpilot/trusted.json")
        if result.aborted:
            console.print(f"[red]aborted[/red]  {result.reason}")
            raise typer.Exit(code=1)
        console.print(f"[dim]done in {result.duration_ms} ms[/dim]")
        return

    mgr = MemoryManager(workspace)
    md_path = mgr.init_project()
    console.print(f"[green]Initialized:[/green] {md_path}")
    console.print("[dim]Edit .gitpilot/GITPILOT.md to add your project conventions.[/dim]")


@cli.command("plugin")
def plugin_cmd(
    action: str = typer.Argument(..., help="install | uninstall | list"),
    source: str = typer.Argument(None, help="Git URL, local path, or plugin name"),
):
    """Manage GitPilot plugins."""
    from .plugins import PluginManager

    mgr = PluginManager()

    if action == "list":
        plugins = mgr.list_installed()
        if not plugins:
            console.print("[dim]No plugins installed.[/dim]")
            return
        table = Table(show_header=True, header_style="bold cyan")
        table.add_column("Name")
        table.add_column("Version")
        table.add_column("Description")
        for p in plugins:
            table.add_row(p.name, p.version, p.description)
        console.print(table)

    elif action == "install":
        if not source:
            console.print("[red]Error:[/red] source is required for install")
            raise typer.Exit(code=1)
        try:
            info = mgr.install(source)
            console.print(f"[green]Installed:[/green] {info.name} v{info.version}")
        except Exception as e:
            console.print(f"[red]Error:[/red] {e}")
            raise typer.Exit(code=1)

    elif action == "uninstall":
        if not source:
            console.print("[red]Error:[/red] plugin name is required")
            raise typer.Exit(code=1)
        if mgr.uninstall(source):
            console.print(f"[green]Uninstalled:[/green] {source}")
        else:
            console.print(f"[yellow]Not found:[/yellow] {source}")

    else:
        console.print(f"[red]Unknown action:[/red] {action}. Use: install, uninstall, list")
        raise typer.Exit(code=1)


@cli.command("skill")
def skill_cmd(
    name: str = typer.Argument(None, help="Skill name to invoke (or 'list')"),
):
    """List or invoke skills."""
    from .skills import SkillManager

    mgr = SkillManager(workspace_path=Path.cwd())
    mgr.load_all()

    if not name or name == "list":
        skills = mgr.list_skills()
        if not skills:
            console.print("[dim]No skills found.[/dim]")
            console.print("[dim]Create .gitpilot/skills/*.md to add skills.[/dim]")
            return
        table = Table(show_header=True, header_style="bold cyan")
        table.add_column("Name")
        table.add_column("Description")
        table.add_column("Auto")
        for s in skills:
            table.add_row(s["name"], s["description"], str(s.get("auto_trigger", False)))
        console.print(table)
    else:
        prompt = mgr.invoke(name)
        if prompt is None:
            console.print(f"[red]Skill not found:[/red] {name}")
            raise typer.Exit(code=1)
        console.print(f"[cyan]/{name}[/cyan]")
        console.print(prompt)


@cli.command("scan")
def scan_cmd(
    path: str = typer.Argument(".", help="Directory or file to scan"),
    min_confidence: float = typer.Option(0.5, "--min-confidence", help="Minimum confidence threshold"),
):
    """Run AI-powered security scan on a directory or file."""
    from .security import SecurityScanner

    scanner = SecurityScanner(min_confidence=min_confidence)
    target = Path(path).resolve()

    if target.is_file():
        findings = scanner.scan_file(str(target))
        if not findings:
            console.print("[green]No security issues found.[/green]")
            return
        table = Table(show_header=True, header_style="bold red")
        table.add_column("Severity")
        table.add_column("Rule")
        table.add_column("Title")
        table.add_column("Line")
        table.add_column("File")
        for f in findings:
            table.add_row(f.severity.value, f.rule_id, f.title, str(f.line_number), f.file_path)
        console.print(table)
    else:
        result = scanner.scan_directory(str(target))
        console.print(f"[cyan]Scanned:[/cyan] {result.files_scanned} files in {result.scan_duration_ms:.0f}ms")
        if not result.findings:
            console.print("[green]No security issues found.[/green]")
            return
        console.print(f"[yellow]Found {len(result.findings)} issues:[/yellow]")
        for sev, count in sorted(result.summary.items()):
            color = "red" if sev in ("critical", "high") else "yellow" if sev == "medium" else "dim"
            console.print(f"  [{color}]{sev}: {count}[/{color}]")
        console.print()
        table = Table(show_header=True, header_style="bold red")
        table.add_column("Severity")
        table.add_column("Rule")
        table.add_column("Title")
        table.add_column("Line")
        table.add_column("File")
        for f in result.findings[:50]:
            table.add_row(f.severity.value, f.rule_id, f.title, str(f.line_number), f.file_path)
        console.print(table)
        if len(result.findings) > 50:
            console.print(f"[dim]... and {len(result.findings) - 50} more[/dim]")


@cli.command("predict")
def predict_cmd(
    context: str = typer.Argument(..., help="Context string to get predictions for"),
):
    """Get proactive suggestions based on context."""
    from .predictions import PredictiveEngine

    engine = PredictiveEngine()
    suggestions = engine.predict(context)

    if not suggestions:
        console.print("[dim]No suggestions for this context.[/dim]")
        return

    for s in suggestions:
        score_color = "green" if s.relevance_score >= 0.8 else "yellow" if s.relevance_score >= 0.6 else "dim"
        console.print(f"  [{score_color}][{s.relevance_score:.0%}][/{score_color}] [bold]{s.title}[/bold]")
        console.print(f"        {s.description}")
        console.print(f"        [cyan]Prompt:[/cyan] {s.prompt}")
        console.print()


@cli.command("list-models")
def list_models_cmd(
    provider: str = typer.Option(
        None,
        "--provider",
        "-p",
        help="LLM provider (openai, claude, watsonx, ollama). Defaults to active provider.",
    )
):
    """List LLM models available for the configured provider."""
    settings = get_settings()

    if provider is None:
        target = settings.provider
    else:
        # Normalize to enum
        try:
            target = LLMProvider(provider)
        except ValueError:
            console.print(f"[red]Unknown provider:[/red] {provider}")
            raise typer.Exit(code=1)

    models, error = list_models_for_provider(target, settings)

    console.print()
    console.print(
        Panel.fit(
            f"[bold cyan]Models for provider[/bold cyan] [white]{target.value}[/white]",
            border_style="cyan",
        )
    )

    if error:
        console.print(f"[yellow]Warning:[/yellow] {error}")

    if not models:
        console.print("No models found.")
        return

    table = Table(show_header=True, header_style="bold cyan")
    table.add_column("#", style="dim", justify="right")
    table.add_column("Model ID", style="white")

    for i, m in enumerate(models, start=1):
        table.add_row(str(i), m)

    console.print(table)
    console.print()


@cli.command("generate")
def generate_cmd(
    message: str = typer.Option(..., "--message", "-m", help="What to generate (e.g. 'Flask hello world app')"),
    output_dir: str = typer.Option(".", "--output", "-o", help="Directory to write generated files into"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be generated without writing files"),
):
    """Generate code locally using the configured LLM.

    Creates files on disk from a natural-language prompt. No GitHub
    required — works with any LLM provider (Ollama, OpenAI, Claude).

    Examples::

        gitpilot generate -m "Create a Flask hello world app"
        gitpilot generate -m "Python CLI with click" -o my-project
        gitpilot generate -m "React component for a todo list" --dry-run
    """
    import re

    settings = get_settings()
    provider_name = settings.provider.value
    model_name = "default"
    provider_settings = getattr(settings, provider_name, None)
    if provider_settings:
        model_name = getattr(provider_settings, "model", None) or "default"

    console.print(f"[dim]Provider:[/dim] {provider_name} · [dim]Model:[/dim] {model_name}")
    console.print(f"[dim]Output:[/dim] {os.path.abspath(output_dir)}")
    console.print()

    prompt = (
        "You are GitPilot, a code generation assistant.\n"
        "Generate the requested project files. For EACH file, output it in this EXACT format:\n"
        "\n"
        "```language filepath\n"
        "...complete file content...\n"
        "```\n"
        "\n"
        "Example:\n"
        "```python app.py\n"
        "from flask import Flask\n"
        "app = Flask(__name__)\n"
        "```\n"
        "\n"
        "Rules:\n"
        "- Opening fence: triple backticks + language + space + relative filepath\n"
        "- Output COMPLETE file content, not snippets\n"
        "- Generate ALL files needed for a working project\n"
        "- Include a README.md if appropriate\n"
        "\n"
        f"User request: {message}\n"
    )

    console.print("[bold]Generating...[/bold]", end="")

    try:
        from .llm_provider import build_llm
        llm = build_llm()
        answer = llm.call([{"role": "user", "content": prompt}])
    except Exception as e:
        console.print(f"\n[red]LLM error:[/red] {e}")
        raise typer.Exit(code=1)

    console.print(" [green]done[/green]\n")

    # Extract structured edits using the same extractor as the API
    from .api import _extract_edits_from_answer

    edits = _extract_edits_from_answer(answer)

    if not edits:
        console.print("[yellow]No files extracted from LLM response.[/yellow]")
        console.print("[dim]Raw response (first 2000 chars):[/dim]")
        console.print(answer[:2000])
        raise typer.Exit(code=1)

    files_written = []
    for edit in edits:
        safe_path = edit["file"]
        if not safe_path:
            continue

        content = edit.get("content", "").rstrip()

        if dry_run:
            console.print(f"  [cyan]Would create:[/cyan] {safe_path} ({len(content)} bytes)")
        else:
            full_path = os.path.join(output_dir, safe_path)
            os.makedirs(os.path.dirname(full_path) or ".", exist_ok=True)
            with open(full_path, "w", encoding="utf-8") as f:
                f.write(content + "\n")
            files_written.append(safe_path)
            console.print(f"  [green]Created:[/green] {safe_path} ({len(content)} bytes)")

    console.print()
    if dry_run:
        console.print(f"[dim]Dry run: {len(edits)} file(s) would be created.[/dim]")
    else:
        console.print(f"[green]Generated {len(files_written)} file(s) in {os.path.abspath(output_dir)}[/green]")



@cli.command("repair")
def repair_cmd(
    repo: str = typer.Option(None, "--repo", "-r", help="Repository URL (overrides plan)"),
    plan: str = typer.Option(..., "--plan", "-p", help="Path to repair-plan.json (RepairRequest)"),
    sandbox: str = typer.Option(None, "--sandbox", help="Sandbox provider, e.g. matrixlab"),
    dry_run: bool = typer.Option(True, "--dry-run/--no-dry-run", help="Dry-run (default): no PR, no push"),
    out: str = typer.Option("repair-response.json", "--out", "-o", help="Output repair-response JSON path"),
    demo: bool = typer.Option(False, "--demo", help="Force offline demo/stub mode"),
):
    """Run the GENERIC GitPilot repair flow from a repair-plan.json.

    Reads a SelfRepair repair-plan (== RepairRequest), generates a patch via
    OllaBridge / any OpenAI-compatible endpoint, optionally validates it in a
    MatrixLab sandbox, prints the patch PREVIEW + summary, and writes
    repair-response.json. In the first wave this NEVER opens a real PR.

    Example::

        gitpilot repair --repo https://github.com/acme/app \
            --plan repair-plan.json --sandbox matrixlab --dry-run
    """
    from .repair.cli import run_cli as _repair_run_cli

    argv: list[str] = ["--plan", plan, "--out", out]
    if repo:
        argv += ["--repo", repo]
    if sandbox:
        argv += ["--sandbox", sandbox]
    if dry_run:
        argv += ["--dry-run"]
    if demo:
        argv += ["--demo"]
    code = _repair_run_cli(argv)
    raise typer.Exit(code=code)
