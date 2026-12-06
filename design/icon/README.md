# App icon

`icon.html` is the source: a Fraunces 600 "T" in the brand lime on a graphite
squircle, sized to the macOS Big Sur+ convention (artwork = 80 % of the
canvas, transparent margin). It needs `../../ui/public/fonts/Fraunces-600.woff2`
next to it to render; copy both into a scratch folder and screenshot the
`#v1` element at 1024×1024 with a transparent background (Playwright works).

Regenerate the platform set from the PNG:

```bash
cd src-tauri && cargo tauri icon ../design/icon/textbased-icon-1024.png
rm -rf icons/android icons/ios   # mobile is not a target
```

`textbased-icon-1024-inverse.png` (graphite on lime) is the alternate for
marketing / light surfaces. `contact-sheet.png` shows all variants at dock
and Finder sizes.
