import {
  Component,
  ElementRef,
  computed,
  inject,
  input,
  output,
  signal,
} from '@angular/core';

import { CaptionStyleId } from '../sidecar.types';
import { IconComponent } from '../icon/icon.component';

/** A caption segment flattened for display: `text` is already the EFFECTIVE
 * text (edited_text ?? F2-override-folded base), in transcribed case — the
 * parent (editor) computes it. The panel never applies CSS casing to this;
 * uppercase etc. is only the video overlay's job. */
export interface CaptionRow {
  id: string;
  startMs: number;
  text: string;
  isEdited: boolean;
}

interface StyleCard {
  id: CaptionStyleId;
  name: string;
}

/**
 * F5 captions panel — the "Captions" tab content (style picker + burn-in
 * toggle + editable segment list). The live video overlay lives in the
 * editor (it needs playback state); this panel is the controls.
 */
@Component({
  selector: 'app-captions-panel',
  standalone: true,
  imports: [IconComponent],
  templateUrl: './captions-panel.component.html',
  styleUrl: './captions-panel.component.css',
})
export class CaptionsPanelComponent {
  private readonly host = inject(ElementRef<HTMLElement>);

  readonly rows = input.required<CaptionRow[]>();
  readonly styleId = input.required<CaptionStyleId>();
  readonly burnIn = input.required<boolean>();
  /** First few transcript words, used to render each preview card in its own
   * style with REAL project text (F5 Phase 4e) rather than placeholder. */
  readonly sampleText = input<string>('');
  /** The segment currently under the playhead, highlighted in the list. */
  readonly activeId = input<string | null>(null);

  readonly styleChange = output<CaptionStyleId>();
  readonly burnInChange = output<boolean>();
  readonly seek = output<number>();                       // emits startMs
  readonly edit = output<{ id: string; text: string }>();
  readonly resetEdit = output<string>();

  readonly styles: StyleCard[] = [
    { id: 'default', name: 'Default' },
    { id: 'highlight', name: 'Highlight' },
    { id: 'editorial', name: 'Editorial' },
    { id: 'code', name: 'Code' },
  ];

  // ---- inline edit state ----
  readonly editingId = signal<string | null>(null);
  readonly editValue = signal<string>('');

  readonly sampleWords = computed<string[]>(() => {
    const t = this.sampleText().trim();
    return t ? t.split(/\s+/).slice(0, 4) : ['your', 'captions', 'here'];
  });
  /** Which sample word the Highlight preview card accents (2nd if present). */
  readonly highlightIdx = computed<number>(() =>
    Math.min(1, this.sampleWords().length - 1),
  );

  pickStyle(id: CaptionStyleId): void {
    if (id !== this.styleId()) this.styleChange.emit(id);
  }

  toggleBurnIn(): void {
    this.burnInChange.emit(!this.burnIn());
  }

  onRowClick(row: CaptionRow): void {
    // Click seeks; double-click edits (the dblclick handler opens the editor).
    this.seek.emit(row.startMs);
  }

  startEdit(row: CaptionRow): void {
    this.editingId.set(row.id);
    this.editValue.set(row.text);
    // Focus + select after the @if swaps the row to its input. Two rAFs:
    // the input isn't in the DOM yet on the same tick.
    requestAnimationFrame(() => requestAnimationFrame(() => {
      const input = this.host.nativeElement.querySelector(
        '.cap-edit-input',
      ) as HTMLInputElement | null;
      if (input) { input.focus(); input.select(); }
    }));
  }

  onEditInput(value: string): void {
    this.editValue.set(value);
  }

  saveEdit(): void {
    const id = this.editingId();
    if (id === null) return;
    this.editingId.set(null);
    this.edit.emit({ id, text: this.editValue().trim() });
  }

  cancelEdit(): void {
    this.editingId.set(null);
  }

  onEditKeydown(e: KeyboardEvent): void {
    if (e.key === 'Enter') {
      e.preventDefault();
      this.saveEdit();
    } else if (e.key === 'Escape') {
      e.preventDefault();
      this.cancelEdit();
    }
  }

  reset(row: CaptionRow, e: Event): void {
    e.stopPropagation();  // don't also seek
    this.resetEdit.emit(row.id);
  }

  formatTs(ms: number): string {
    const s = Math.floor(ms / 1000);
    const m = Math.floor(s / 60);
    return `${m}:${(s % 60).toString().padStart(2, '0')}`;
  }
}
