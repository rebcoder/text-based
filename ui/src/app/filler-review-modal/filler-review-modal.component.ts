import {
  Component,
  DestroyRef,
  computed,
  ElementRef,
  inject,
  input,
  OnInit,
  output,
  signal,
  viewChild,
} from '@angular/core';
import { FillerMatch, Word } from '../sidecar.types';

/**
 * F3 Phase 3c — filler review modal.
 *
 * Receives the list of fillers awaiting review (accepted === null) plus
 * the full transcript words (for rendering context snippets). Emits
 * `cancel` (close, no changes) or `confirm` with two id-sets — accepted
 * and rejected — for the parent to commit as one batched op.
 *
 * Built without a modal library on purpose. The whole thing is one
 * component, fixed-position overlay, focus-trap done manually.
 */
@Component({
  selector: 'app-filler-review-modal',
  standalone: true,
  templateUrl: './filler-review-modal.component.html',
  styleUrl: './filler-review-modal.component.css',
})
export class FillerReviewModalComponent implements OnInit {
  private readonly destroyRef = inject(DestroyRef);
  private readonly host = inject(ElementRef<HTMLElement>);

  /** Fillers awaiting decision. */
  readonly pendingFillers = input.required<FillerMatch[]>();
  /** Full transcript words — used to render 3-word context snippets. */
  readonly transcriptWords = input.required<Word[]>();

  readonly cancel = output<void>();
  readonly confirm = output<{ accepted: Set<string>; rejected: Set<string> }>();

  /** Set of filler ids currently checked. Initialized to all-checked
   * (default per F3 prompt 3c). */
  readonly checkedIds = signal<Set<string>>(new Set());

  private readonly dialogEl = viewChild<ElementRef<HTMLElement>>('dialogEl');

  readonly checkedCount = computed<number>(() => this.checkedIds().size);
  readonly totalCount = computed<number>(() => this.pendingFillers().length);

  ngOnInit(): void {
    // Default: all fillers selected.
    this.checkedIds.set(new Set(this.pendingFillers().map((f) => f.id)));

    // Keyboard: Esc cancels. Tab/Shift-Tab focus-trap inside the modal.
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key === 'Escape') {
        ev.preventDefault();
        this.cancel.emit();
        return;
      }
      if (ev.key === 'Tab') {
        this.handleTabTrap(ev);
      }
    };
    window.addEventListener('keydown', onKey, true);
    this.destroyRef.onDestroy(() => window.removeEventListener('keydown', onKey, true));

    // Focus the dialog so the next Tab lands somewhere predictable.
    // Two rAFs because the modal is inserted via @if — DOM isn't ready
    // yet on the same tick.
    requestAnimationFrame(() => requestAnimationFrame(() => {
      const dlg = this.dialogEl()?.nativeElement;
      if (dlg) {
        const first = dlg.querySelector<HTMLElement>('button, input');
        first?.focus();
      }
    }));
  }

  toggle(id: string): void {
    this.checkedIds.update((s) => {
      const next = new Set(s);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });
  }

  deselectAll(): void {
    this.checkedIds.set(new Set());
  }

  onBackdropClick(): void {
    // Clicking the dimmed overlay is the same as Cancel — no state
    // change. The dialog itself stops the event so clicks inside the
    // dialog don't bubble up here.
    this.cancel.emit();
  }

  onDialogClick(ev: MouseEvent): void {
    ev.stopPropagation();
  }

  onConfirm(): void {
    const accepted = new Set(this.checkedIds());
    const rejected = new Set<string>();
    for (const f of this.pendingFillers()) {
      if (!accepted.has(f.id)) rejected.add(f.id);
    }
    this.confirm.emit({ accepted, rejected });
  }

  /** Returns the 3-word-before + 3-word-after context for a filler.
   * Empty string for the part if we're near the transcript edges. */
  contextSnippet(filler: FillerMatch): { before: string; matched: string; after: string } {
    const words = this.transcriptWords();
    const first = filler.word_ids[0];
    const last = filler.word_ids[filler.word_ids.length - 1];
    const before = words.slice(Math.max(0, first - 3), first).map((w) => w.text).join(' ');
    const after = words.slice(last + 1, last + 1 + 3).map((w) => w.text).join(' ');
    const matched = filler.word_ids.map((i) => words[i]?.text ?? '').join(' ');
    return { before, matched, after };
  }

  formatTime(ms: number): string {
    // Whole seconds — a creator scanning the list doesn't need centiseconds
    // (that read as model-speak). UI/UX audit M5.
    const totalSec = Math.round(ms / 1000);
    const m = Math.floor(totalSec / 60);
    const s = `${totalSec % 60}`.padStart(2, '0');
    return `${m}:${s}`;
  }

  isChecked(id: string): boolean {
    return this.checkedIds().has(id);
  }

  /** Constrain Tab focus to the modal so the user can't tab into the
   * background transcript while reviewing. */
  private handleTabTrap(ev: KeyboardEvent): void {
    const dlg = this.dialogEl()?.nativeElement;
    if (!dlg) return;
    const focusables = dlg.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])',
    );
    if (focusables.length === 0) return;
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    const active = document.activeElement as HTMLElement | null;
    if (ev.shiftKey && active === first) {
      ev.preventDefault();
      last.focus();
    } else if (!ev.shiftKey && active === last) {
      ev.preventDefault();
      first.focus();
    }
  }
}
