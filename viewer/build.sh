#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build
app=build/青柠视窗.app
work=$(mktemp -d build/viewer.XXXXXX)
trap 'rm -rf "$work"' EXIT
bundle="$work/青柠视窗.app"
mkdir -p "$bundle/Contents/MacOS"
cp viewer/Info.plist "$bundle/Contents/"
swiftc -O -o "$bundle/Contents/MacOS/HoverView" viewer/View.swift
plutil -lint "$bundle/Contents/Info.plist"
codesign --force --sign - --options runtime "$bundle"
codesign --verify --strict --deep "$bundle"
if [[ -e "$app" ]]; then
    echo "Move the existing $app aside before rebuilding." >&2
    exit 1
fi
mv "$bundle" "$app"
echo "Built $app"
