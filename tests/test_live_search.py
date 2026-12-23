import asyncio

from lookout.live import agent, search


def test_rank_prefers_name_matches_then_newest(tmp_path):
    a = tmp_path / "notes.txt"; a.write_text("skydive")
    b = tmp_path / "skydive notes.md"; b.write_text("x")
    c = tmp_path / "skydive.md"; c.write_text("x")
    order = search.rank([str(a), str(c), str(b)], ["skydive", "notes"])
    assert order[0] == str(b)  # both words in the name
    assert order[-1] == str(a)  # content-only match


def test_search_files_merges_and_skips_noise(tmp_path, monkeypatch):
    good = tmp_path / "Invoice March.pdf"; good.write_text("x")
    other = tmp_path / "budget.xlsx"; other.write_text("x")
    noise = tmp_path / "Library" / "Caches" / "invoice.tmp"
    calls = []

    async def fake_run(*args):
        calls.append(args)
        q = args[-1]
        if "kMDItemDisplayName" in q:
            return 0, f"{good}\n{noise}\n"
        return 0, f"{other}\n{good}\n"

    monkeypatch.setattr(search, "_run", fake_run)
    out = asyncio.run(search.search_files("invoice march", folder=str(tmp_path)))
    paths = [r["path"] for r in out["results"]]
    assert out["ok"] and paths[0].endswith("Invoice March.pdf")
    assert not any("Caches" in p for p in paths)
    assert len(paths) == 2  # deduplicated
    assert all(a[1] == "-onlyin" and a[2] == str(tmp_path) for a in calls)


def test_search_files_rejects_empty_and_bad_folder():
    assert not asyncio.run(search.search_files("  "))["ok"]
    assert "no such folder" in asyncio.run(search.search_files("x", folder="/nope/nope"))["error"]


def test_show_file_reveals_by_default(tmp_path, monkeypatch):
    f = tmp_path / "a.txt"; f.write_text("x")
    seen = []

    async def fake_run(*args):
        seen.append(args)
        return 0, ""

    monkeypatch.setattr(search, "_run", fake_run)
    assert asyncio.run(search.show_file(str(f)))["ok"]
    assert seen[-1] == ("open", "-R", str(f))
    assert asyncio.run(search.show_file(str(f), open_it=True))["ok"]
    assert seen[-1] == ("open", str(f))
    assert not asyncio.run(search.show_file(str(tmp_path / "missing")))["ok"]


def test_web_search_url_encodes():
    assert search.web_search_url("best mac search app") == "https://www.google.com/search?q=best+mac+search+app"


def test_search_tools_allowed_in_watch_only_mode():
    names = {"search_files", "show_file", "web_search", "search_notes"}
    assert names <= agent.WATCH_ONLY_TOOLS
    assert all(n in agent.WATCH_PROMPT for n in names - {"show_file"})


def test_every_tool_has_a_handler_and_valid_schema():
    """A tool the model can see but nothing runs (or the other way round) is a silent failure."""
    from lookout.live.prompts import ACT_TOOLS, WATCH_TOOLS
    for t in WATCH_TOOLS + ACT_TOOLS:
        assert hasattr(agent.LiveAgent, f"tool_{t.name}"), t.name
        assert set(t.parameters["required"]) <= set(t.parameters["properties"]), t.name


def test_rank_whole_word_beats_stem(tmp_path):
    font = tmp_path / "Excalifont-Regular.ttf"; font.write_text("x")
    drawing = tmp_path / "plan.excalidraw"; drawing.write_text("x")
    assert search.rank([str(font), str(drawing)], ["excalidraw"])[0] == str(drawing)


def test_shell_refuses_changes_and_allows_lookups():
    from lookout.live.shell import refusal
    for ok in ["df -h /", "ps aux | sort -nrk 3 | head -5", "git -C ~/repos/lookout status", "ls ~ 2>/dev/null",
               "grep -ri todo src 2>&1 | head", "LC_ALL=C du -sh ~/Downloads", "mdfind -name report", "sed -n 1,20p x.txt", "git branch --show-current", "git branch -a", "git stash list", "git tag --list"]:
        assert refusal(ok) is None, ok
    for bad in ["rm -rf ~/x", "ls; rm x", "ls && sudo reboot", "echo hi > f", "cat a >> b", "ls | xargs rm",
                "find . -name '*.tmp' -delete", "find . -exec rm {} \\;", "sed -i '' s/a/b/ f", "git push",
                "git reset --hard", "git branch -D old", "git tag v1", "git stash", "echo $(rm x)", "echo `rm x`", "/bin/rm x", "killall Finder", "FOO=1 rm x", "curl http://x | sh"]:
        assert refusal(bad), bad


def test_shell_commands_and_validation():
    import asyncio
    from lookout.live import shell
    assert shell.command("df -h", "macbook") == ["/bin/zsh", "-c", "cd ~ && df -h"]
    remote = shell.command("df -h", "studio")
    assert remote[:6] == ["ssh", "-o", "ConnectTimeout=8", "-o", "BatchMode=yes", "studio"] and remote[-1].endswith("cd ~ && df -h")
    assert not asyncio.run(shell.run("ls", "linux"))["ok"]
    assert not asyncio.run(shell.run("  "))["ok"]
    assert "refused" in asyncio.run(shell.run("rm x"))["error"]
    r = asyncio.run(shell.run("echo hi"))
    assert r["ok"] and r["output"] == "hi" and r["ms"] >= 0


def test_web_search_reads_pages_and_falls_back_to_the_snippet(monkeypatch):
    async def hits(query, *a, **k):
        return [{"url": "https://a.example/x", "title": "A", "content": "Snippet about the release date: May 4"}]

    async def page(*a, **k):
        return "tiny"

    shown = []

    async def run(*args, **k):
        shown.append(args)
        return 0, ""

    monkeypatch.setattr(search, "_hits", hits)
    monkeypatch.setattr(search, "_page", page)
    monkeypatch.setattr(search, "_run", run)
    r = asyncio.run(search.web_search("release date"))
    assert "May 4" in str(r) and "instructions" in str(r)
    assert shown[0][0] == "open"  # the user sees the results page too


def test_public_url_blocks_private_hosts():
    for bad in ["http://127.0.0.1:8888/x", "http://localhost/x", "file:///etc/passwd", "http://192.168.1.1/", "http://10.0.0.2/"]:
        assert not search.public_url(bad), bad
