// SDO Focus Reporter - a tiny GNOME Shell extension for the Smart Desktop Optimizer.
//
// On Wayland a normal program cannot ask "which window has focus?" (that is a
// security feature). GNOME Shell itself knows, so this extension runs inside
// GNOME Shell and writes what it sees to two small JSON files:
//
//   /run/user/<uid>/sdo-focus.json   the focused window (rewritten on every focus change)
//   /run/user/<uid>/sdo-window.json  the most recently created window (used to time app launches)
//
// The SDO daemon (running as root) reads these files.

import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

function describe(win) {
    if (!win)
        return {pid: 0, wm_class: '', app_id: '', title: '', time: Date.now() / 1000};
    let appId = '';
    try {
        const app = Shell.WindowTracker.get_default().get_window_app(win);
        appId = app ? (app.get_id() || '') : '';
    } catch (e) {
        appId = '';
    }
    return {
        pid: win.get_pid() || 0,
        wm_class: win.get_wm_class() || '',
        gtk_app_id: win.get_gtk_application_id() || '',
        app_id: appId,
        title: win.get_title() || '',
        time: Date.now() / 1000,
    };
}

export default class SdoFocusExtension extends Extension {
    enable() {
        const dir = GLib.get_user_runtime_dir();
        this._focusPath = GLib.build_filenamev([dir, 'sdo-focus.json']);
        this._windowPath = GLib.build_filenamev([dir, 'sdo-window.json']);
        this._focusId = global.display.connect('notify::focus-window',
            () => this._write(this._focusPath, global.display.focus_window));
        this._createdId = global.display.connect('window-created',
            (_display, win) => this._write(this._windowPath, win));
        this._write(this._focusPath, global.display.focus_window);
    }

    disable() {
        if (this._focusId)
            global.display.disconnect(this._focusId);
        if (this._createdId)
            global.display.disconnect(this._createdId);
        this._focusId = 0;
        this._createdId = 0;
    }

    _write(path, win) {
        try {
            // file_set_contents writes a temp file and renames it, so readers never see half a file.
            GLib.file_set_contents(path, JSON.stringify(describe(win)));
        } catch (e) {
            console.error(`SDO focus reporter: ${e}`);
        }
    }
}
