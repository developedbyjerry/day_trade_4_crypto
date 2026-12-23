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


class Repo(unittest.TestCase):
    def test_eleven_skill_folders_at_the_root(self):
        found = sorted(d for d in os.listdir(ROOT)
                       if os.path.isfile(os.path.join(ROOT, d, "SKILL.md")))
        self.assertEqual(found, sorted(SKILLS))

    def test_root_is_an_exact_allowlist(self):
        # .git* and Claude Code's local .claude folder (worktrees, settings) are not part of the repo
        root = sorted(d for d in os.listdir(ROOT) if not d.startswith(".git") and d != ".claude")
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
        block = re.compile(r"^# --- shared: ([\w-]+) ---\n(.*?)^# --- end shared: \1 ---$", re.M | re.S)
        copies = {}
        for s in SKILLS:
            for f in sorted(os.listdir(os.path.join(ROOT, s))):
                if f.endswith(".py"):
                    with open(os.path.join(ROOT, s, f), encoding="utf-8") as fh:
                        for name, body in block.findall(fh.read()):
                            copies.setdefault(name, []).append(("%s/%s" % (s, f), body))
        for name, found in copies.items():
            for where, body in found[1:]:
                self.assertEqual(body, found[0][1], "%s differs between %s and %s" % (name, found[0][0], where))
        self.assertEqual([w for w, _ in copies.get("proxy-equities", [])],
                         ["trader-analyst/facts.py", "trader-pelosi/ptr.py"])

    def test_paper_trading_is_the_default(self):
        with open(os.path.join(ROOT, "trader-budget", "config.example.json")) as fh:
            cfg = json.load(fh)
        self.assertIs(cfg["paper"], True)
        self.assertIs(cfg.get("allow_options", False), False)


if __name__ == "__main__":
    unittest.main()
