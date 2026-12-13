#!/usr/bin/env python3
"""Fix remaining tool=coding harness -> tool=opencode in log.txt"""
text = open("E:/Orchestrate/hackerrank-orchestrate-december26/log.txt").read()
text = text.replace("tool=coding harness", "tool=opencode")
open("E:/Orchestrate/hackerrank-orchestrate-december26/log.txt", "w").write(text)
print("Fixed tool=coding harness references")
