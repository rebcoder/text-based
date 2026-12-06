import { Component, input } from '@angular/core';

/**
 * UI/UX audit M7 — a small inline-SVG icon set replacing the emoji/dingbat
 * mix (🔊/▶/↶/↗/×…). Every glyph is a stroke path inheriting `currentColor`,
 * so icons pick up token colors (incl. lime active states) and render
 * identically on macOS and Windows WebView2 — unlike emoji, which the audit
 * flagged as the biggest "screenshot tell." Paths are Lucide (MIT).
 */
export type IconName =
  | 'back'
  | 'undo'
  | 'redo'
  | 'export'
  | 'play'
  | 'pause'
  | 'volume'
  | 'volume-low'
  | 'mute'
  | 'chevron-up'
  | 'chevron-down'
  | 'close'
  | 'reset'
  | 'check'
  | 'alert';

@Component({
  selector: 'app-icon',
  standalone: true,
  template: `
    <svg
      [attr.width]="size()"
      [attr.height]="size()"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      stroke-width="2"
      stroke-linecap="round"
      stroke-linejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      @switch (name()) {
        @case ('back') { <path d="M19 12H5" /><path d="m12 19-7-7 7-7" /> }
        @case ('undo') { <path d="M9 14 4 9l5-5" /><path d="M4 9h11a5 5 0 0 1 0 10h-1" /> }
        @case ('redo') { <path d="m15 14 5-5-5-5" /><path d="M20 9H9a5 5 0 0 0 0 10h1" /> }
        @case ('export') { <path d="M7 17 17 7" /><path d="M7 7h10v10" /> }
        @case ('play') { <path d="m6 3 14 9-14 9V3z" fill="currentColor" stroke="none" /> }
        @case ('pause') { <rect x="6" y="4" width="4" height="16" rx="1" fill="currentColor" stroke="none" /><rect x="14" y="4" width="4" height="16" rx="1" fill="currentColor" stroke="none" /> }
        @case ('volume') { <path d="M11 5 6 9H2v6h4l5 4V5z" /><path d="M15.5 8.5a5 5 0 0 1 0 7" /><path d="M19 5a9 9 0 0 1 0 14" /> }
        @case ('volume-low') { <path d="M11 5 6 9H2v6h4l5 4V5z" /><path d="M15.5 8.5a5 5 0 0 1 0 7" /> }
        @case ('mute') { <path d="M11 5 6 9H2v6h4l5 4V5z" /><path d="m22 9-6 6" /><path d="m16 9 6 6" /> }
        @case ('chevron-up') { <path d="m18 15-6-6-6 6" /> }
        @case ('chevron-down') { <path d="m6 9 6 6 6-6" /> }
        @case ('close') { <path d="M18 6 6 18" /><path d="m6 6 12 12" /> }
        @case ('reset') { <path d="M3 12a9 9 0 1 0 3-6.7L3 8" /><path d="M3 3v5h5" /> }
        @case ('check') { <path d="M20 6 9 17l-5-5" /> }
        @case ('alert') { <path d="M12 9v4" /><path d="M12 17h.01" /><path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z" /> }
      }
    </svg>
  `,
  styles: [`
    :host { display: inline-flex; align-items: center; justify-content: center; line-height: 0; }
    svg { display: block; }
  `],
})
export class IconComponent {
  readonly name = input.required<IconName>();
  readonly size = input<number>(16);
}
