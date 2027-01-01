# -*- coding: utf-8 -*-
"""CLI 层：子命令注册、离线可跑的自检命令、路径与格式解析。"""
import argparse
from pathlib import Path

import pytest

import novel_scraper as ns

EXPECTED_COMMANDS = {"list", "search", "scan", "compare", "fetch", "pack", "merge", "run", "doctor"}


def _registered_commands():
    parser = ns.build_parser()
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    return set(sub.choices.keys())


def test_all_expected_subcommands_registered():
    assert _registered_commands() == EXPECTED_COMMANDS


def test_main_without_command_returns_2():
    assert ns.main([]) == 2


def test_list_runs_offline_and_prints_sites(tmp_path, capsys):
    assert ns.main(["list", "-o", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "deqixss" in out
    assert "bqginfo" in out


def test_doctor_runs_offline_and_is_healthy(tmp_path, capsys):
    assert ns.main(["doctor", "-o", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "可以干活" in out


def test_resolve_out_dir_defaults_to_cwd():
    assert ns.resolve_out_dir(None) == Path.cwd().resolve()


def test_resolve_out_dir_expands_user():
    got = ns.resolve_out_dir("~/novel-out")
    assert got == (Path.home() / "novel-out").resolve()


@pytest.mark.parametrize("raw,cfg_formats,expected", [
    (None, {"output": {"formats": ["md"]}}, ["md"]),
    ("txt,md", {"output": {"formats": ["md"]}}, ["txt", "md"]),
    ("", {"output": {"formats": ["md"]}}, ["md"]),
])
def test_parse_formats(raw, cfg_formats, expected):
    assert ns.parse_formats(raw, cfg_formats) == expected


def test_parse_formats_defaults_to_txt():
    assert ns.parse_formats(None, {}) == ["txt"]
