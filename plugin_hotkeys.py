from __future__ import annotations

from diagnostics import logged_operation

import ctypes
import queue
import threading
import time
from dataclasses import dataclass
from ctypes import wintypes
from typing import Callable

from plugin_api import MOD_ALT, MOD_ALTGR, MOD_CONTROL, MOD_LEFT_CONTROL, MOD_RIGHT_CONTROL, MOD_SHIFT, MOD_WIN, HotkeySpec
from windows_platform import (
    HC_ACTION,
    HOOKPROC,
    KBDLLHOOKSTRUCT,
    PlatformError,
    WH_KEYBOARD_LL,
    WM_KEYDOWN,
    WM_KEYUP,
    WM_QUIT,
    WM_SYSKEYDOWN,
    WM_SYSKEYUP,
    kernel32,
    user32,
    win_error,
)


START_TIMEOUT_SECONDS = 2.0
STOP_TIMEOUT_SECONDS = 2.0

# A passive low-level hook is deliberate: RegisterHotKey reserves the input for
# FenSoundSwitch. Plugin shortcuts must instead run alongside the foreground app.
_MODIFIER_FLAGS = {
    0x10: MOD_SHIFT,
    0xA0: MOD_SHIFT,
    0xA1: MOD_SHIFT,
    0x11: MOD_CONTROL,
    0xA2: MOD_LEFT_CONTROL,
    0xA3: MOD_RIGHT_CONTROL,
    0x12: MOD_ALT,
    0xA4: MOD_ALT,
    0xA5: MOD_ALT,
    0x5B: MOD_WIN,
    0x5C: MOD_WIN,
}
_CANONICAL_MODIFIER_KEYS = {
    0xA0: 0x10,  # Left Shift -> Shift
    0xA1: 0x10,  # Right Shift -> Shift
    0xA2: 0x11,  # Left Ctrl -> Ctrl
    0xA3: 0x11,  # Right Ctrl -> Ctrl
    0xA4: 0x12,  # Left Alt -> Alt
    0xA5: 0x12,  # Right Alt -> Alt
    0x5C: 0x5B,  # Right Win -> Win
}


class HotkeyRegistrationError(PlatformError):
    pass


class HotkeyConflictError(HotkeyRegistrationError):
    pass


@dataclass(frozen=True)
class _RouteBinding:
    hotkey: HotkeySpec
    consume: bool


@dataclass(frozen=True)
class _ActionBinding:
    hotkey: HotkeySpec
    consume: bool
    event: str = "keypress"


class PluginHotkeyController:
    """Observes action/route shortcuts and consumes only configured held key pairs."""

    def __init__(
        self,
        on_hotkey: Callable[[str], None],
        on_error: Callable[[Exception], None],
        on_route_key: Callable[[str, bool], None] | None = None,
    ) -> None:
        self.on_hotkey = on_hotkey
        self.on_error = on_error
        self.on_route_key = on_route_key or (lambda _binding_id, _pressed: None)
        self._ready = threading.Event()
        self._active = threading.Event()
        self._stopping = threading.Event()
        self._thread_id = 0
        self._hook_handle: wintypes.HANDLE | None = None
        self._start_error: Exception | None = None
        self._binding_lock = threading.Lock()
        self._bindings_by_plugin: dict[str, _ActionBinding] = {}
        self._plugins_by_hotkey: dict[tuple[HotkeySpec, str], str] = {}
        self._route_bindings: dict[str, _RouteBinding] = {}
        self._routes_by_hotkey: dict[HotkeySpec, str] = {}
        self._held_route_keys: dict[int, tuple[str, HotkeySpec, bool]] = {}
        self._held_action_keys: dict[int, bool] = {}
        self._held_action_hotkeys: dict[int, HotkeySpec] = {}
        self._pending_modifier_actions: dict[int, tuple[str, bool]] = {}
        self._altgr_synthetic_ctrl: set[int] = set()
        self._held_modifier_keys: set[int] = set()
        self._pressed_keys: set[int] = set()
        self._dispatch_queue: queue.Queue[tuple[str, str] | None] = queue.Queue()
        self._thread = threading.Thread(
            target=self._hook_loop,
            name="plugin-hotkey-loop",
            daemon=True,
        )
        self._dispatch_thread = threading.Thread(
            target=self._dispatch_loop,
            name="plugin-hotkey-dispatch",
            daemon=True,
        )
        # Keep the ctypes callback strongly referenced for the hook lifetime.
        self._hook_callback = HOOKPROC(self._keyboard_proc)

    @property
    def is_active(self) -> bool:
        return self._active.is_set()

    @logged_operation
    def start(self, timeout: float = START_TIMEOUT_SECONDS) -> None:
        if timeout <= 0:
            raise ValueError("Plugin hotkey startup timeout must be positive.")
        deadline = time.monotonic() + timeout
        self._dispatch_thread.start()
        self._thread.start()
        if not self._ready.wait(timeout):
            self.stop(max(0.0, deadline - time.monotonic()))
            raise PlatformError("Timed out while starting plugin hotkeys.")
        if self._start_error is not None:
            self.stop(max(0.0, deadline - time.monotonic()))
            raise PlatformError(f"Failed to start plugin hotkeys: {self._start_error}") from self._start_error
        if self._hook_handle is None or not self._active.is_set():
            self.stop(max(0.0, deadline - time.monotonic()))
            raise PlatformError("Failed to start plugin hotkeys.")

    def set_binding(
        self,
        plugin_id: str,
        hotkey: HotkeySpec | None,
        *,
        consume: bool = False,
        event: str = "keypress",
        timeout: float = START_TIMEOUT_SECONDS,
    ) -> None:
        if timeout <= 0:
            raise ValueError("Plugin hotkey update timeout must be positive.")
        if not self._active.is_set() or self._stopping.is_set():
            raise HotkeyRegistrationError("Plugin hotkeys are not running.")
        if not isinstance(consume, bool):
            raise ValueError("Action shortcut consume setting must be true or false.")
        if event not in {"keypress", "keyrelease"}:
            raise ValueError("Action shortcut event must be keypress or keyrelease.")
        self._apply_binding(plugin_id, hotkey, consume, event)

    def set_route_binding(self, binding_id: str, hotkey: HotkeySpec | None, *, consume: bool = False) -> None:
        """Register a repeatable route key with an explicit consumption policy."""
        if not self._active.is_set() or self._stopping.is_set():
            raise HotkeyRegistrationError("Plugin hotkeys are not running.")
        if not isinstance(consume, bool):
            raise ValueError("Route keyboard consume setting must be true or false.")
        with self._binding_lock:
            old_binding = self._route_bindings.get(binding_id)
            if old_binding is not None and old_binding.hotkey == hotkey and old_binding.consume == consume:
                return
            if hotkey is not None:
                other = self._routes_by_hotkey.get(hotkey) or self._action_owner_for_hotkey(hotkey)
                if other is not None and other != binding_id:
                    raise HotkeyConflictError(f"{hotkey.label} is already used by {other}.")
            if old_binding is not None:
                self._routes_by_hotkey.pop(old_binding.hotkey, None)
                self._route_bindings.pop(binding_id, None)
                self._release_route_binding_locked(binding_id)
            if hotkey is not None:
                self._route_bindings[binding_id] = _RouteBinding(hotkey, consume)
                self._routes_by_hotkey[hotkey] = binding_id

    def _release_route_binding_locked(self, binding_id: str) -> None:
        for virtual_key, (held_binding, _hotkey, _consume) in tuple(self._held_route_keys.items()):
            if held_binding == binding_id:
                del self._held_route_keys[virtual_key]
                self.on_route_key(binding_id, False)

    def _release_inactive_route_keys(self) -> None:
        with self._binding_lock:
            modifiers = self._current_modifiers()
            for virtual_key, (binding_id, hotkey, _consume) in tuple(self._held_route_keys.items()):
                if hotkey.modifiers != modifiers:
                    del self._held_route_keys[virtual_key]
                    self.on_route_key(binding_id, False)

    def _release_all_route_keys(self) -> None:
        with self._binding_lock:
            for virtual_key, (binding_id, _hotkey, _consume) in tuple(self._held_route_keys.items()):
                del self._held_route_keys[virtual_key]
                self.on_route_key(binding_id, False)

    def _apply_binding(self, plugin_id: str, hotkey: HotkeySpec | None, consume: bool = False, event: str = "keypress") -> None:
        with self._binding_lock:
            old_hotkey = self._bindings_by_plugin.get(plugin_id)
            if old_hotkey is not None and old_hotkey.hotkey == hotkey and old_hotkey.consume == consume and old_hotkey.event == event:
                return
            if hotkey is not None:
                other_plugin = self._plugins_by_hotkey.get((hotkey, event)) or self._routes_by_hotkey.get(hotkey)
                if other_plugin is not None and other_plugin != plugin_id:
                    raise HotkeyConflictError(
                        f"{hotkey.label} is already used by plugin {other_plugin}."
                    )
            if old_hotkey is not None:
                self._plugins_by_hotkey.pop((old_hotkey.hotkey, old_hotkey.event), None)
                del self._bindings_by_plugin[plugin_id]
            if hotkey is not None:
                self._bindings_by_plugin[plugin_id] = _ActionBinding(hotkey, consume, event)
                self._plugins_by_hotkey[(hotkey, event)] = plugin_id

    def _action_owner_for_hotkey(self, hotkey: HotkeySpec) -> str | None:
        for (bound_hotkey, _event), plugin_id in self._plugins_by_hotkey.items():
            if bound_hotkey == hotkey:
                return plugin_id
        return None

    def _current_modifiers(self) -> int:
        flags = 0
        for virtual_key in self._held_modifier_keys:
            flags |= _MODIFIER_FLAGS[virtual_key]
        # Windows keyboards normally emit a synthetic Ctrl press before the
        # right-Alt press for AltGr. Once right Alt is held, expose that
        # physical chord as AltGr instead of Ctrl+Alt. A real left/right
        # Ctrl+Alt chord never has VK_RMENU held and remains unchanged.
        if 0xA5 in self._held_modifier_keys:
            flags &= ~(MOD_ALT | MOD_CONTROL | MOD_LEFT_CONTROL | MOD_RIGHT_CONTROL)
            flags |= MOD_ALTGR
        return flags

    @staticmethod
    def _canonical_virtual_key(virtual_key: int) -> int:
        if virtual_key in (0xA2, 0xA3):
            return virtual_key
        return _CANONICAL_MODIFIER_KEYS.get(virtual_key, virtual_key)

    @staticmethod
    def _legacy_modifier_hotkey(hotkey: HotkeySpec) -> HotkeySpec | None:
        modifiers = hotkey.modifiers
        if modifiers & (MOD_LEFT_CONTROL | MOD_RIGHT_CONTROL):
            modifiers = (modifiers & ~(MOD_LEFT_CONTROL | MOD_RIGHT_CONTROL)) | MOD_CONTROL
        if hotkey.virtual_key in (0xA2, 0xA3) and not hotkey.modifiers:
            return HotkeySpec(0, 0x11)
        if modifiers != hotkey.modifiers:
            return HotkeySpec(modifiers, hotkey.virtual_key)
        return None

    def _resolve_pending_modifier_action(self, virtual_key: int, w_param: int) -> bool:
        """Resolve a Ctrl key action once we know whether Ctrl was AltGr's synthetic prefix."""
        pending = self._pending_modifier_actions.pop(0xA2, None)
        if pending is None:
            return False
        if virtual_key == 0xA5 and w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
            self._altgr_synthetic_ctrl.add(0xA2)
            return True
        plugin_id, consume = pending
        self._held_action_keys[0xA2] = consume
        self._dispatch_queue.put(plugin_id)
        return False

    def _keyboard_proc(self, n_code: int, w_param: int, l_param: int) -> int:
        if n_code != HC_ACTION:
            return user32.CallNextHookEx(self._hook_handle, n_code, w_param, l_param)
        try:
            consume = False
            key_info = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            virtual_key = int(key_info.vkCode)
            suppress_right_alt = self._resolve_pending_modifier_action(virtual_key, w_param)
            modifier_flag = _MODIFIER_FLAGS.get(virtual_key)
            if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                was_modifier = modifier_flag is not None
                if was_modifier:
                    # Capture Ctrl/Alt/Shift/Win themselves as a key, while
                    # keeping Ctrl+X semantics based on the modifiers held
                    # before X arrives.
                    hotkey = HotkeySpec(self._current_modifiers(), self._canonical_virtual_key(virtual_key))
                if modifier_flag is not None:
                    self._held_modifier_keys.add(virtual_key)
                if virtual_key not in self._pressed_keys:
                    self._pressed_keys.add(virtual_key)
                    if not was_modifier:
                        hotkey = HotkeySpec(self._current_modifiers(), virtual_key)
                    self._held_action_hotkeys[virtual_key] = hotkey
                    with self._binding_lock:
                        lookup_hotkey = hotkey
                        plugin_id = self._plugins_by_hotkey.get((lookup_hotkey, "keypress"))
                        route_binding = self._routes_by_hotkey.get(lookup_hotkey)
                        legacy_hotkey = self._legacy_modifier_hotkey(hotkey)
                        if legacy_hotkey is not None:
                            plugin_id = plugin_id or self._plugins_by_hotkey.get((legacy_hotkey, "keypress"))
                            route_binding = route_binding or self._routes_by_hotkey.get(legacy_hotkey)
                        if route_binding is not None and self._active.is_set():
                            route = self._route_bindings[route_binding]
                            self._held_route_keys[virtual_key] = (route_binding, hotkey, route.consume)
                            consume = route.consume
                    if plugin_id is not None and self._active.is_set():
                        action = self._bindings_by_plugin.get(plugin_id)
                        if action is not None:
                            self._held_action_keys[virtual_key] = action.consume
                            consume = action.consume
                            if action.event == "keypress":
                                if virtual_key == 0xA2 and not suppress_right_alt:
                                    self._pending_modifier_actions[virtual_key] = (plugin_id, action.consume)
                                    self._held_action_keys.pop(virtual_key, None)
                                else:
                                    self._dispatch_queue.put(plugin_id)
                    if route_binding is not None and self._active.is_set():
                        self.on_route_key(route_binding, True)
                else:
                    with self._binding_lock:
                        held = self._held_route_keys.get(virtual_key)
                        action_consume = self._held_action_keys.get(virtual_key, False)
                    consume = (held is not None and held[2]) or action_consume
                    if held is not None and self._active.is_set():
                        self.on_route_key(held[0], True)
            elif w_param in (WM_KEYUP, WM_SYSKEYUP):
                synthetic_ctrl = False
                if modifier_flag is not None:
                    # Modifiers are tracked separately for combinations, but
                    # must also leave the pressed-key set after every release
                    # so the next Ctrl/Alt/Shift/Win press is not mistaken for
                    # an auto-repeat.
                    self._pressed_keys.discard(virtual_key)
                    with self._binding_lock:
                        held = self._held_route_keys.pop(virtual_key, None)
                        action_consume = self._held_action_keys.pop(virtual_key, False)
                    held_action_hotkey = self._held_action_hotkeys.pop(virtual_key, None)
                    synthetic_ctrl = virtual_key in self._altgr_synthetic_ctrl
                    self._altgr_synthetic_ctrl.discard(virtual_key)
                    if held is not None:
                        self.on_route_key(held[0], False)
                        consume = held[2]
                    consume = consume or action_consume
                    self._held_modifier_keys.discard(virtual_key)
                    self._release_inactive_route_keys()
                else:
                    self._pressed_keys.discard(virtual_key)
                    with self._binding_lock:
                        held = self._held_route_keys.pop(virtual_key, None)
                        action_consume = self._held_action_keys.pop(virtual_key, False)
                    held_action_hotkey = self._held_action_hotkeys.pop(virtual_key, None)
                    if held is not None:
                        self.on_route_key(held[0], False)
                        consume = held[2]
                    consume = consume or action_consume
                # Modifier-only shortcuts are registered with no modifier bit
                # (the key itself is the virtual key). Remove the released
                # modifier before matching its key-release binding.
                release_hotkey = held_action_hotkey or HotkeySpec(self._current_modifiers(), self._canonical_virtual_key(virtual_key))
                with self._binding_lock:
                    release_plugin = self._plugins_by_hotkey.get((release_hotkey, "keyrelease")) if not synthetic_ctrl else None
                    legacy_hotkey = self._legacy_modifier_hotkey(release_hotkey)
                    if release_plugin is None and legacy_hotkey is not None and not synthetic_ctrl:
                        release_plugin = self._plugins_by_hotkey.get((legacy_hotkey, "keyrelease"))
                    action = self._bindings_by_plugin.get(release_plugin) if release_plugin else None
                if action is not None and action.event == "keyrelease" and self._active.is_set():
                    self._dispatch_queue.put((release_plugin, "keyrelease"))
        except Exception as exc:
            self._release_all_route_keys()
            # A hook/dispatch error must fail open for the current event too.
            consume = False
            if not self._stopping.is_set():
                try:
                    self.on_error(exc)
                except Exception:
                    pass
        if consume and self._active.is_set():
            return 1
        return user32.CallNextHookEx(self._hook_handle, n_code, w_param, l_param)

    def _hook_loop(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()
        module_handle = kernel32.GetModuleHandleW(None)
        try:
            hook_handle = user32.SetWindowsHookExW(
                WH_KEYBOARD_LL, self._hook_callback, module_handle, 0
            )
            if not hook_handle:
                raise win_error("SetWindowsHookExW failed for plugin hotkeys")
            self._hook_handle = hook_handle
            if not self._stopping.is_set():
                self._active.set()
            self._ready.set()
            message = wintypes.MSG()
            while not self._stopping.is_set():
                result = user32.GetMessageW(ctypes.byref(message), None, 0, 0)
                if result == -1:
                    raise win_error("Plugin hotkey GetMessageW failed")
                if result == 0:
                    break
                user32.TranslateMessage(ctypes.byref(message))
                user32.DispatchMessageW(ctypes.byref(message))
        except Exception as exc:
            if not self._ready.is_set():
                self._start_error = exc
                self._ready.set()
            elif not self._stopping.is_set():
                try:
                    self.on_error(exc)
                except Exception:
                    pass
        finally:
            self._active.clear()
            self._release_all_route_keys()
            with self._binding_lock:
                self._bindings_by_plugin.clear()
                self._plugins_by_hotkey.clear()
                self._route_bindings.clear()
                self._routes_by_hotkey.clear()
                self._held_action_keys.clear()
                self._held_action_hotkeys.clear()
                self._pending_modifier_actions.clear()
            self._held_modifier_keys.clear()
            self._altgr_synthetic_ctrl.clear()
            self._pressed_keys.clear()
            if self._hook_handle is not None:
                user32.UnhookWindowsHookEx(self._hook_handle)
                self._hook_handle = None
            self._dispatch_queue.put(None)

    def _dispatch_loop(self) -> None:
        while True:
            item = self._dispatch_queue.get()
            if item is None:
                return
            if isinstance(item, tuple):
                plugin_id, event = item
            else:
                plugin_id, event = item, "keypress"
            try:
                try:
                    self.on_hotkey(plugin_id, event)
                except TypeError:
                    self.on_hotkey(plugin_id)
            except Exception as exc:
                try:
                    self.on_error(exc)
                except Exception:
                    pass

    def _request_stop(self) -> None:
        self._stopping.set()
        self._active.clear()
        self._release_all_route_keys()
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        else:
            self._dispatch_queue.put(None)

    @logged_operation
    def stop(self, timeout: float = STOP_TIMEOUT_SECONDS) -> bool:
        if timeout < 0:
            raise ValueError("Plugin hotkey stop timeout cannot be negative.")
        deadline = time.monotonic() + timeout
        self._request_stop()
        if self._thread.is_alive():
            self._thread.join(max(0.0, deadline - time.monotonic()))
        if self._dispatch_thread.is_alive():
            self._dispatch_queue.put(None)
            self._dispatch_thread.join(max(0.0, deadline - time.monotonic()))
        return not self._thread.is_alive() and not self._dispatch_thread.is_alive()
