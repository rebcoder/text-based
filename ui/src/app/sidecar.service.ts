import { Injectable } from '@angular/core';
import { invoke } from '@tauri-apps/api/core';

/**
 * Bridge between the Angular WebView and the Python sidecar.
 *
 * Two resolution modes for the sidecar port:
 *
 * 1. **Tauri WebView (production)** — calls the `get_sidecar_port` Rust
 *    command, which returns the port the Tauri shell reserved at launch.
 *    See docs/decisions/0003-port-handshake.md.
 *
 * 2. **Browser (E2E tests)** — Angular dev server loaded in a regular
 *    browser via `?port=NNNN`. The Tauri `invoke()` call would throw
 *    because `window.__TAURI_INTERNALS__` isn't injected; we detect
 *    that and fall back to the URL param. Used by Playwright tests
 *    that exercise the UI without a real Tauri shell.
 */
@Injectable({ providedIn: 'root' })
export class SidecarService {
  private baseUrl: string | null = null;

  async ready(): Promise<string> {
    if (this.baseUrl !== null) return this.baseUrl;
    const port = await this.resolvePort();
    this.baseUrl = `http://127.0.0.1:${port}`;
    return this.baseUrl;
  }

  async health(): Promise<HealthResponse> {
    const base = await this.ready();
    const res = await fetch(`${base}/health`);
    if (!res.ok) {
      throw new Error(`sidecar /health returned HTTP ${res.status}`);
    }
    return (await res.json()) as HealthResponse;
  }

  private async resolvePort(): Promise<number> {
    if (this.isTauri()) {
      return invoke<number>('get_sidecar_port');
    }
    const fromUrl = this.portFromQueryString();
    if (fromUrl !== null) return fromUrl;
    throw new Error(
      'Not running inside Tauri and no `?port=NNNN` query param provided. ' +
      'For E2E tests, load Angular with ?port=<sidecar-port>.',
    );
  }

  private isTauri(): boolean {
    // Tauri 2.x injects this global into the WebView at load time. Its
    // presence is the canonical "am I inside Tauri?" check.
    return typeof window !== 'undefined' && (window as any).__TAURI_INTERNALS__ !== undefined;
  }

  private portFromQueryString(): number | null {
    if (typeof window === 'undefined') return null;
    const params = new URLSearchParams(window.location.search);
    const raw = params.get('port');
    if (!raw) return null;
    const port = Number(raw);
    return Number.isFinite(port) && port > 0 && port < 65536 ? port : null;
  }
}

export interface HealthResponse {
  status: string;
  service: string;
}
