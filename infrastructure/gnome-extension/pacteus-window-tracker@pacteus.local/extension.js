import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import { Extension } from 'resource:///org/gnome/shell/extensions/extension.js';

const IFACE_XML = `
<node>
  <interface name="org.gnome.Shell.Extensions.PacteusWindowTracker">
    <method name="GetFocusedWindow">
      <arg type="s" direction="out" name="window"/>
    </method>
    <method name="GetMainWindowMinimized">
      <arg type="u" direction="in" name="pid"/>
      <arg type="b" direction="out" name="minimized"/>
    </method>
    <method name="SetCompanionAbove">
      <arg type="u" direction="in" name="pid"/>
      <arg type="b" direction="in" name="above"/>
      <arg type="b" direction="out" name="applied"/>
    </method>
    <method name="GetCompanionGeometry">
      <arg type="u" direction="in" name="pid"/>
      <arg type="s" direction="out" name="geometry"/>
    </method>
    <method name="SetCompanionPosition">
      <arg type="u" direction="in" name="pid"/>
      <arg type="i" direction="in" name="x"/>
      <arg type="i" direction="in" name="y"/>
      <arg type="b" direction="out" name="applied"/>
    </method>
    <method name="ActivateMainWindow">
      <arg type="u" direction="in" name="pid"/>
      <arg type="b" direction="out" name="activated"/>
    </method>
    <signal name="MainWindowMinimizedChanged">
      <arg type="u" name="pid"/>
      <arg type="b" name="minimized"/>
    </signal>
  </interface>
</node>
`;

const MAIN_TITLES = new Set(['Pacteus', 'Personal OS']);
const COMPANION_TITLES = new Set(['Pacteus Companion', 'Personal OS Companion']);

export default class PacteusWindowTrackerExtension extends Extension {
    enable() {
        this._trackedWindows = new Map();
        this._abovePids = new Map();
        this._desiredPosByPid = new Map();
        this._applyingAbove = false;
        this._applyingPos = false;
        this._pendingActivate = null;

        this._dbusImpl = Gio.DBusExportedObject.wrapJSObject(IFACE_XML, this);
        this._dbusImpl.export(
            Gio.DBus.session,
            '/org/gnome/Shell/Extensions/PacteusWindowTracker'
        );

        for (const actor of global.get_window_actors()) {
            this._watchWindow(actor.meta_window);
        }
        this._windowCreatedId = global.display.connect('window-created', (_display, win) => {
            this._watchWindow(win);
            this._syncCompanionIfTracked(win);
            this._tryPendingActivate(win);
        });
        this._wmMapId = global.window_manager.connect('map', (_wm, actor) => {
            if (actor && actor.meta_window) {
                this._watchWindow(actor.meta_window);
                this._syncCompanionIfTracked(actor.meta_window);
                this._tryPendingActivate(actor.meta_window);
            }
        });
        this._focusWindowId = global.display.connect('notify::focus-window', () => {
            this._reassertAllTrackedCompanions();
        });
        this._demandsAttentionId = global.display.connect('window-demands-attention', (_display, win) => {
            if (!win || !MAIN_TITLES.has(win.get_title())) {
                return;
            }
            const pid = this._winPid(win);
            const hasPending = Boolean(
                this._pendingActivate &&
                this._pendingActivate.pid === pid &&
                Date.now() <= this._pendingActivate.until
            );
            const isTracked = Boolean(this._abovePids && this._abovePids.has(pid));
            if (hasPending || isTracked) {
                if (hasPending) {
                    this._pendingActivate = null;
                }
                this._activateWindow(win);
            }
        });
    }

    disable() {
        if (this._windowCreatedId) {
            global.display.disconnect(this._windowCreatedId);
            this._windowCreatedId = null;
        }
        if (this._wmMapId) {
            global.window_manager.disconnect(this._wmMapId);
            this._wmMapId = null;
        }
        if (this._focusWindowId) {
            global.display.disconnect(this._focusWindowId);
            this._focusWindowId = null;
        }
        if (this._demandsAttentionId) {
            global.display.disconnect(this._demandsAttentionId);
            this._demandsAttentionId = null;
        }
        if (this._trackedWindows) {
            for (const [win, ids] of this._trackedWindows.entries()) {
                for (const id of ids) {
                    try {
                        win.disconnect(id);
                    } catch {
                        // window already disposed
                    }
                }
            }
            this._trackedWindows.clear();
            this._trackedWindows = null;
        }
        if (this._abovePids) {
            this._abovePids.clear();
            this._abovePids = null;
        }
        if (this._desiredPosByPid) {
            this._desiredPosByPid.clear();
            this._desiredPosByPid = null;
        }
        this._pendingActivate = null;
        if (this._dbusImpl) {
            this._dbusImpl.unexport();
            this._dbusImpl = null;
        }
    }

    _winPid(win) {
        return win && typeof win.get_pid === 'function' ? win.get_pid() >>> 0 : 0;
    }

    _watchWindow(win) {
        if (!win || !this._trackedWindows || this._trackedWindows.has(win)) {
            return;
        }
        const minId = win.connect('notify::minimized', () => {
            if (!this._dbusImpl || !MAIN_TITLES.has(win.get_title())) {
                return;
            }
            const pid = this._winPid(win);
            this._dbusImpl.emit_signal(
                'MainWindowMinimizedChanged',
                new GLib.Variant('(ub)', [pid, Boolean(win.minimized)])
            );
        });
        const titleId = win.connect('notify::title', () => {
            this._syncCompanionIfTracked(win);
        });
        const aboveId = win.connect('notify::above', () => {
            if (this._applyingAbove || !COMPANION_TITLES.has(win.get_title())) {
                return;
            }
            const pid = this._winPid(win);
            if (this._abovePids && this._abovePids.get(pid) === true && !win.is_above()) {
                this._applyCompanionStacking(win, true);
            }
        });
        const posId = win.connect('position-changed', () => {
            if (this._applyingPos || !COMPANION_TITLES.has(win.get_title())) {
                return;
            }
            try {
                const pid = this._winPid(win);
                const r = win.get_frame_rect();
                if (this._desiredPosByPid) {
                    this._desiredPosByPid.set(pid, { x: r.x, y: r.y });
                }
            } catch {
                // ignore
            }
        });
        const unmId = win.connect('unmanaged', () => {
            this._unwatchWindow(win);
        });
        this._trackedWindows.set(win, [minId, titleId, aboveId, posId, unmId]);
    }

    _unwatchWindow(win) {
        if (!win || !this._trackedWindows) return;
        const ids = this._trackedWindows.get(win);
        if (ids) {
            for (const id of ids) {
                try {
                    win.disconnect(id);
                } catch {
                    // ignore
                }
            }
            this._trackedWindows.delete(win);
        }
    }

    _findWindowByTitles(pid, titlesSet) {
        for (const actor of global.get_window_actors()) {
            const w = actor.meta_window;
            if (!w) continue;
            if (this._winPid(w) === (pid >>> 0) && titlesSet.has(w.get_title())) {
                return w;
            }
        }
        return null;
    }

    _activateWindow(win) {
        if (!win) return;
        try {
            if (win.minimized && typeof win.unminimize === 'function') {
                win.unminimize();
            }
            const activeWs = global.workspace_manager.get_active_workspace();
            if (
                activeWs &&
                typeof win.get_workspace === 'function' &&
                typeof win.change_workspace === 'function' &&
                win.get_workspace() !== activeWs
            ) {
                win.change_workspace(activeWs);
            }
            win.activate(global.get_current_time());
        } catch {
            // ignore transient compositor errors while mapping/activating
        }
    }

    _tryPendingActivate(win) {
        if (!win || !this._pendingActivate || !MAIN_TITLES.has(win.get_title())) {
            return;
        }
        const pid = this._winPid(win);
        if (pid === this._pendingActivate.pid && Date.now() <= this._pendingActivate.until) {
            this._pendingActivate = null;
            this._activateWindow(win);
        }
    }

    _applyCompanionStacking(compWin, above) {
        if (!compWin) return;
        this._applyingAbove = true;
        try {
            if (above) {
                if (!compWin.is_above()) {
                    compWin.make_above();
                }
                if (
                    compWin.get_window_type() === Meta.WindowType.NORMAL &&
                    typeof compWin.is_on_all_workspaces === 'function' &&
                    !compWin.is_on_all_workspaces()
                ) {
                    compWin.stick();
                }
                compWin.raise();
            } else if (compWin.is_above()) {
                compWin.unmake_above();
            }
        } catch {
            // ignore transient compositor errors while mapping/unmapping
        } finally {
            this._applyingAbove = false;
        }
    }

    _applyCompanionPosition(compWin, pos) {
        if (!compWin || !pos) return;
        this._applyingPos = true;
        try {
            compWin.move_frame(false, Math.round(pos.x), Math.round(pos.y));
        } catch {
            // ignore transient compositor errors while moving
        } finally {
            this._applyingPos = false;
        }
    }

    _syncCompanionIfTracked(win) {
        if (!win || !COMPANION_TITLES.has(win.get_title())) {
            return;
        }
        const pid = this._winPid(win);
        if (this._desiredPosByPid && this._desiredPosByPid.has(pid)) {
            const pos = this._desiredPosByPid.get(pid);
            this._applyCompanionPosition(win, pos);
            GLib.timeout_add(GLib.PRIORITY_DEFAULT, 45, () => {
                const latest = this._desiredPosByPid?.get(pid) || pos;
                this._applyCompanionPosition(win, latest);
                return GLib.SOURCE_REMOVE;
            });
        }
        if (this._abovePids && this._abovePids.get(pid) === true) {
            this._applyCompanionStacking(win, true);
        }
    }

    _reassertAllTrackedCompanions() {
        if (!this._abovePids || this._abovePids.size === 0) {
            return;
        }
        const focusWin = global.display.get_focus_window();
        if (focusWin && typeof focusWin.is_fullscreen === 'function' && focusWin.is_fullscreen()) {
            return;
        }
        for (const [pid, above] of this._abovePids.entries()) {
            if (!above) continue;
            if (focusWin && MAIN_TITLES.has(focusWin.get_title()) && this._winPid(focusWin) === pid) {
                continue;
            }
            const compWin = this._findWindowByTitles(pid, COMPANION_TITLES);
            if (compWin) {
                this._applyCompanionStacking(compWin, true);
            }
        }
    }

    GetFocusedWindow() {
        const win = global.display.get_focus_window();
        if (!win) {
            return '{}';
        }
        return JSON.stringify({
            wm_class: win.get_wm_class() || '',
            title: win.get_title() || '',
            pid: this._winPid(win),
        });
    }

    GetMainWindowMinimized(pid) {
        const mainWin = this._findWindowByTitles(pid, MAIN_TITLES);
        return Boolean(mainWin && mainWin.minimized);
    }

    SetCompanionAbove(pid, above) {
        const normalizedPid = pid >>> 0;
        const desired = Boolean(above);
        if (this._abovePids) {
            this._abovePids.set(normalizedPid, desired);
        }
        const compWin = this._findWindowByTitles(normalizedPid, COMPANION_TITLES);
        if (compWin) {
            this._applyCompanionStacking(compWin, desired);
            return true;
        }
        return false;
    }

    GetCompanionGeometry(pid) {
        const normalizedPid = pid >>> 0;
        const compWin = this._findWindowByTitles(normalizedPid, COMPANION_TITLES);
        if (compWin) {
            try {
                const r = compWin.get_frame_rect();
                if (this._desiredPosByPid) {
                    this._desiredPosByPid.set(normalizedPid, { x: r.x, y: r.y });
                }
                return JSON.stringify({ x: r.x, y: r.y, width: r.width, height: r.height });
            } catch {
                // ignore
            }
        }
        const saved = this._desiredPosByPid ? this._desiredPosByPid.get(normalizedPid) : null;
        return saved ? JSON.stringify(saved) : '{}';
    }

    SetCompanionPosition(pid, x, y) {
        const normalizedPid = pid >>> 0;
        const pos = { x: Math.round(x), y: Math.round(y) };
        if (this._desiredPosByPid) {
            this._desiredPosByPid.set(normalizedPid, pos);
        }
        const compWin = this._findWindowByTitles(normalizedPid, COMPANION_TITLES);
        if (compWin) {
            this._applyCompanionPosition(compWin, pos);
            return true;
        }
        return false;
    }

    ActivateMainWindow(pid) {
        const normalizedPid = pid >>> 0;
        this._pendingActivate = {
            pid: normalizedPid,
            until: Date.now() + 2500,
        };
        const mainWin = this._findWindowByTitles(normalizedPid, MAIN_TITLES);
        if (mainWin) {
            this._pendingActivate = null;
            this._activateWindow(mainWin);
            return true;
        }
        return false;
    }
}
