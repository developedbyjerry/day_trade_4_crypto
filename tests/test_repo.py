import json
import os
import re
import unittest

from _load import ROOT

# the eleven skill folders (names kept from the equities version)
SKILLS = ["trader-scanner", "trader-news", "trader-entry", "trader-exit", "trader-timemachine",
          "trader-risk", "trader-budget", "trader-broker", "trader-alerts", "trader-analyst",
          "trader-pelosi"]
REPO = "developedbyjerry/day_trade_4_crypto"
ABOUT = ("11 Claude skills for 24/7 crypto day trading, 1x long Spot on Binance USDT pairs: scan the liquid "
         "pairs, track breaking news, time every entry and exit, and replay every outcome before you risk a dollar.")
# skills on the way to an order carry the safety block
ORDER_PATH = ["trader-scanner", "trader-entry", "trader-exit", "trader-timemachine", "trader-budget",
              "trader-risk", "trader-broker", "trader-alerts"]
V1_ONLY = ["trader-copycat", "trader-screener", "trader-tax", "trader-rebalance"]
# every Shared Block and the scripts that carry it (ADR 0001). A block may start with one script.
# When you add a script here, also add it under "errors" if its blocks raise, and under any block they use
SHARED_BLOCKS = {
    "errors": ["trader-scanner/scan.py", "trader-entry/entry.py", "trader-exit/exit.py",
               "trader-timemachine/timemachine.py", "trader-budget/size.py", "trader-risk/check.py",
               "trader-broker/ticket.py", "trader-alerts/alerts.py",
               "trader-news/news.py"],
    "precision": ["trader-scanner/scan.py", "trader-entry/entry.py", "trader-exit/exit.py",
                  "trader-timemachine/timemachine.py", "trader-budget/size.py", "trader-risk/check.py",
                  "trader-broker/ticket.py", "trader-alerts/alerts.py"],
    "clock": ["trader-scanner/scan.py", "trader-entry/entry.py", "trader-exit/exit.py",
              "trader-timemachine/timemachine.py", "trader-budget/size.py", "trader-risk/check.py",
              "trader-broker/ticket.py", "trader-alerts/alerts.py",
              "trader-news/news.py"],
    "closed-bars": ["trader-scanner/scan.py", "trader-entry/entry.py", "trader-exit/exit.py",
                    "trader-timemachine/timemachine.py", "trader-broker/ticket.py"],
    "fill-rules": ["trader-timemachine/timemachine.py", "trader-broker/ticket.py"],
    "dns": ["trader-scanner/scan.py", "trader-entry/entry.py", "trader-exit/exit.py",
            "trader-timemachine/timemachine.py", "trader-budget/size.py", "trader-risk/check.py",
            "trader-broker/ticket.py", "trader-alerts/alerts.py",
            "trader-news/news.py"],
    "market-data": ["trader-scanner/scan.py", "trader-entry/entry.py", "trader-exit/exit.py",
                    "trader-timemachine/timemachine.py", "trader-budget/size.py", "trader-risk/check.py",
                    "trader-broker/ticket.py", "trader-alerts/alerts.py"],
    "net-risk": ["trader-exit/exit.py", "trader-budget/size.py", "trader-risk/check.py"],
    "order-list": ["trader-budget/size.py", "trader-risk/check.py", "trader-broker/ticket.py"],
    "proxy-equities": ["trader-analyst/facts.py", "trader-pelosi/ptr.py", "trader-news/news.py"],
}


# the only marker lines accepted, and anything that looks like an attempt at one
SHARED_MARKER = re.compile(r"# --- (end )?shared: ([a-z0-9]+(?:-[a-z0-9]+)*) ---")
LOOKS_LIKE_MARKER = re.compile(r"^\s*#\s*-*\s*(end\s+)?shared\s*:", re.I)


def shared_blocks(sources):
    """{where: text} -> {name: [(where, body), ...]}, for blocks between shared markers (ADR 0001)."""
    copies = {}
    for where, text in sources.items():
        name, body = None, []
        for number, line in enumerate(text.splitlines(keepends=True), 1):
            if not LOOKS_LIKE_MARKER.match(line):
                if name:
                    body.append(line)
                continue
            marker = SHARED_MARKER.fullmatch(line.rstrip("\n"))
            if not marker:
                raise ValueError("%s line %d: not a shared marker, write '# --- shared: <kebab-name> ---' "
                                 "or '# --- end shared: <kebab-name> ---' at column 0" % (where, number))
            is_end, found = marker.groups()
            if not is_end:
                if name:
                    raise ValueError("%s: shared block %s starts inside %s" % (where, found, name))
                name, body = found, []
            elif not name:
                raise ValueError("%s: end of shared block %s with no begin" % (where, found))
            elif found != name:
                break  # reported below: the open block has no end marker of its own
            elif any(w == where for w, _ in copies.get(name, [])):
                raise ValueError("%s: shared block %s appears twice" % (where, name))
            else:
                copies.setdefault(name, []).append((where, "".join(body)))
                name = None
        if name:
            raise ValueError("%s: shared block %s has no end marker" % (where, name))
    return copies


def frontmatter(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    m = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    return (m.group(1) if m else ""), text


def every_text_file():
    for base, dirs, files in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for f in files:
            if f.endswith((".md", ".py", ".json", ".csv", ".txt", ".xml")) or f == "LICENSE":
                yield os.path.join(base, f)


class SharedBlockMarkers(unittest.TestCase):
    def test_finds_a_well_formed_block(self):
        text = "x = 1\n# --- shared: errors ---\nclass BlockError(Exception):\n    pass\n# --- end shared: errors ---\n"
        self.assertEqual(shared_blocks({"trader-risk/check.py": text}),
                         {"errors": [("trader-risk/check.py", "class BlockError(Exception):\n    pass\n")]})

    def test_a_begin_marker_with_no_end_fails(self):
        text = "# --- shared: errors ---\nclass BlockError(Exception):\n    pass\n# --- end shared: error ---\n"
        with self.assertRaisesRegex(ValueError, r"trader-risk/check.py: shared block errors has no end marker"):
            shared_blocks({"trader-risk/check.py": text})

    def test_an_end_marker_with_no_begin_fails(self):
        text = "x = 1\n# --- end shared: errors ---\n"
        with self.assertRaisesRegex(ValueError, r"trader-risk/check.py: end of shared block errors with no begin"):
            shared_blocks({"trader-risk/check.py": text})

    def test_a_block_inside_another_fails(self):
        text = ("# --- shared: market-data ---\n# --- shared: dns ---\nx = 1\n# --- end shared: dns ---\n"
                "# --- end shared: market-data ---\n")
        with self.assertRaisesRegex(ValueError, r"trader-scanner/scan.py: shared block dns starts inside market-data"):
            shared_blocks({"trader-scanner/scan.py": text})

    def test_one_block_twice_in_a_file_fails(self):
        once = "# --- shared: dns ---\nx = 1\n# --- end shared: dns ---\n"
        with self.assertRaisesRegex(ValueError, r"trader-scanner/scan.py: shared block dns appears twice"):
            shared_blocks({"trader-scanner/scan.py": once + "y = 2\n" + once})

    def test_a_marker_that_is_not_exactly_the_format_fails(self):
        for bad in ("    # --- shared: dns ---",       # indented
                    "# --- shared: dns ---  ",         # trailing spaces
                    "#--- shared: dns ---",            # spacing
                    "# --- shared: Market_Data ---",   # not kebab-case
                    "# --- End shared: dns ---"):
            with self.assertRaisesRegex(ValueError, r"trader-scanner/scan\.py line 2: not a shared marker, write "
                                                    r"'# --- shared: <kebab-name> ---'", msg=bad):
                shared_blocks({"trader-scanner/scan.py": "x = 1\n" + bad + "\n"})


class Repo(unittest.TestCase):
    def test_eleven_skill_folders_at_the_root(self):
        found = sorted(d for d in os.listdir(ROOT)
                       if os.path.isfile(os.path.join(ROOT, d, "SKILL.md")))
        self.assertEqual(found, sorted(SKILLS))

    def test_root_is_an_exact_allowlist(self):
        # .git*, Claude Code's local .claude folder (worktrees, settings) and your own trader folder
        # (ignored by git) are not part of the repo
        root = sorted(d for d in os.listdir(ROOT) if not d.startswith(".git") and d not in (".claude", "trader"))
        self.assertEqual(root, sorted([".claude-plugin", "AGENTS.md", "GLOSSARY.md", "LICENSE", "README.md",
                                       "docs", "intent", "tests"] + SKILLS))

    def test_skill_md_lives_only_in_the_eleven_folders(self):
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in (".git", ".claude", "__pycache__")]
            if "SKILL.md" in files:
                self.assertIn(os.path.relpath(base, ROOT), SKILLS)

    def test_frontmatter_name_and_description(self):
        for s in SKILLS:
            fm, text = frontmatter(os.path.join(ROOT, s, "SKILL.md"))
            self.assertIn("name: %s\n" % s, fm + "\n", s)
            self.assertRegex(fm, r"description: ", s)
            self.assertGreater(len(fm), 200, "%s description is too thin" % s)
            self.assertGreater(len(text.splitlines()), 60, s)

    def test_order_path_skills_carry_the_safety_rule(self):
        for s in ORDER_PATH:
            _, text = frontmatter(os.path.join(ROOT, s, "SKILL.md"))
            low = " ".join(text.lower().split())
            self.assertIn("not financial advice", low, s)
            self.assertIn("yes", low, s)

    def test_plugin_manifest_points_at_the_root_skills(self):
        with open(os.path.join(ROOT, ".claude-plugin", "plugin.json")) as fh:
            plugin = json.load(fh)
        self.assertEqual(plugin["name"], "day-trader-skill")
        self.assertEqual(plugin["skills"], "./")
        self.assertEqual(plugin["description"], ABOUT)
        self.assertEqual(plugin["repository"], "https://github.com/" + REPO)
        self.assertEqual(plugin["homepage"], "https://github.com/" + REPO)
        with open(os.path.join(ROOT, ".claude-plugin", "marketplace.json")) as fh:
            market = json.load(fh)
        self.assertEqual(market["name"], "day-trader-skill")
        self.assertEqual(market["plugins"][0]["name"], "day-trader-skill")
        self.assertEqual(market["plugins"][0]["homepage"], "https://github.com/" + REPO)
        self.assertIn("crypto", market["plugins"][0]["description"])

    def test_readme_carries_the_reel_copy(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            readme = " ".join(fh.read().split())
        self.assertTrue(readme.startswith("# The Day Trader skill"))
        for line in (ABOUT,
                     "https://github.com/%s install skill" % REPO,
                     "/plugin marketplace add " + REPO,
                     "/plugin install day-trader-skill@day-trader-skill",
                     "## Network", "1.1.1.1", "equities-v2",
                     "## Fine print"):
            self.assertIn(line, readme)
        for s in SKILLS:
            self.assertIn("/" + s, readme, s)

    def test_no_em_dashes_and_no_personal_email(self):
        for path in every_text_file():
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            rel = os.path.relpath(path, ROOT)
            if not rel.startswith(os.path.join("tests", "fixtures")):  # fixtures are real data, kept as published
                self.assertNotIn("\u2014", text, rel)
            self.assertNotIn("jakeschincariol" + "@" + "gmail.com", text, rel)  # built, so this file passes too

    def test_no_v1_only_skill_is_left_behind(self):
        for path in every_text_file():
            rel = os.path.relpath(path, ROOT)
            if rel.startswith("tests" + os.sep) or rel == "README.md":
                continue  # the README points v1 users to the v1 commit
            with open(path, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            for old in V1_ONLY:
                self.assertNotIn(old, text, rel)

    def test_every_tool_runs_on_python_3_8(self):
        # no 3.9+ only modules or syntax in the tools (the README promises 3.8)
        for s in SKILLS:
            folder = os.path.join(ROOT, s)
            for f in os.listdir(folder):
                if not f.endswith(".py"):
                    continue
                with open(os.path.join(folder, f), encoding="utf-8") as fh:
                    src = fh.read()
                for bad in ("import zoneinfo", "from zoneinfo", ".removeprefix(", ".removesuffix(",
                            "match ", "list[", "dict[", "tuple["):
                    if bad == "match ":
                        self.assertNotRegex(src, r"(?m)^\s+match \w+.*:$", "%s/%s" % (s, f))
                    elif bad.endswith("["):
                        self.assertNotRegex(src, r"(?<![\w.])%s" % re.escape(bad), "%s/%s" % (s, f))
                    else:
                        self.assertNotIn(bad, src, "%s/%s" % (s, f))

    def test_crypto_limits_ship_in_the_example_config(self):
        with open(os.path.join(ROOT, "trader-budget", "config.example.json")) as fh:
            cfg = json.load(fh)
        # limits are in USDT, the only quote currency
        self.assertEqual({k: cfg.get(k) for k in ("max_order_usdt", "min_order_usdt", "max_loss_per_trade_usdt",
                                                  "max_daily_loss_usdt")},
                         {"max_order_usdt": 4000, "min_order_usdt": 5, "max_loss_per_trade_usdt": 50,
                          "max_daily_loss_usdt": 150})
        self.assertEqual(cfg["max_trades_per_day"], 3)
        self.assertEqual(cfg["min_reward_risk"], 1.0)
        self.assertEqual(cfg["max_hold_minutes"], 480)
        self.assertEqual((cfg["taker_fee_pct"], cfg["maker_fee_pct"]), (0.10, 0.10))
        self.assertIn("slippage_pct", cfg)
        self.assertIn("entry_buffer_pct", cfg)
        self.assertEqual((cfg["top_n"], cfg["min_24h_volume_usdt"]), (25, 50000000))
        self.assertEqual(cfg["broker"], "binance")
        # 24/7: quiet hours are off unless the trader sets them
        self.assertIsNone(cfg.get("no_entries_before"))
        self.assertIsNone(cfg.get("no_entries_after"))
        for gone in ("max_order_usd", "min_order_usd", "max_loss_per_trade_usd", "max_daily_loss_usd",
                     "fractional", "flat_by", "pdt_guard"):
            self.assertNotIn(gone, cfg, gone)
        # long-only Spot with a stop, always (ADR 0002)
        self.assertIs(cfg["require_stop"], True)
        self.assertIs(cfg.get("allow_short", False), False)
        self.assertIs(cfg.get("allow_margin", False), False)
        self.assertIs(cfg.get("allow_options", False), False)

    def test_shared_blocks_are_identical_copies(self):
        # ADR 0001: shared code is copied per skill between "# --- shared: <name> ---" and
        # "# --- end shared: <name> ---"; every copy of one name must match byte for byte
        # (text mode, so line endings from a Windows checkout do not count)
        sources = {}
        for s in SKILLS:
            for f in sorted(os.listdir(os.path.join(ROOT, s))):
                if f.endswith(".py"):
                    with open(os.path.join(ROOT, s, f), encoding="utf-8") as fh:
                        sources["%s/%s" % (s, f)] = fh.read()
        copies = shared_blocks(sources)
        # every block, and every script that carries it, is listed: a script cannot drop its markers unnoticed
        self.assertEqual({name: sorted(w for w, _ in found) for name, found in copies.items()},
                         {name: sorted(where) for name, where in SHARED_BLOCKS.items()})
        for name, found in copies.items():
            for where, body in found[1:]:
                self.assertEqual(body, found[0][1], "%s differs between %s and %s" % (name, found[0][0], where))

    def test_paper_trading_is_the_default(self):
        with open(os.path.join(ROOT, "trader-budget", "config.example.json")) as fh:
            cfg = json.load(fh)
        self.assertIs(cfg["paper"], True)
        self.assertIs(cfg.get("allow_options", False), False)


if __name__ == "__main__":
    unittest.main()
