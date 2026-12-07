#!/bin/bash
# Commit + push the working branch: collector code and capture data.
cd ~/Projects/"Major Project" || exit 1
git add scripts/overnight_collector.py scripts/phone_collector.py data/captures 2>/dev/null
git diff --cached --quiet && exit 0
git commit -m "capture: $(date +%Y-%m-%d\ %H:%M\ IST) session data + collector" >/dev/null
git push origin "$(git branch --show-current)"
