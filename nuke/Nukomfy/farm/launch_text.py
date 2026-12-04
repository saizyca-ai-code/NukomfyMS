"""ComfyUI 啟動參數的文字寫法 ↔ Dispatcher 的 {args, env}（docs/DESIGN.md §8.4）。

給 Launch config 對話框用，不 import Qt。

- 參數照命令列寫，跟 bat 裡 `main.py` 後面那串一樣：
  `--lowvram --cuda-device 0 --output-directory "\\\\server\\share\\out"`
  `--port=8199` 也可以。反斜線照原樣保留，有空白的值用雙引號包起來。
  `!--lowvram`：單台時拿掉共用預設的這一項（存成 null）。
- 環境變數一行一個 `KEY=VALUE`；`!KEY` 拿掉共用預設的這一項；`#` 開頭是註解。
"""


class LaunchTextError(ValueError):
    pass


def _tokenize(text):
    """以空白分開；雙引號內的空白保留，引號本身去掉；反斜線不轉義。"""
    tokens, cur, in_quote, has = [], [], False, False
    for ch in text or '':
        if ch == '"':
            in_quote = not in_quote
            has = True
        elif ch.isspace() and not in_quote:
            if has:
                tokens.append(''.join(cur))
            cur, has = [], False
        else:
            cur.append(ch)
            has = True
    if in_quote:
        raise LaunchTextError('A double quote is not closed.')
    if has:
        tokens.append(''.join(cur))
    return tokens


def _is_option(tok):
    return tok.startswith('--') or tok.startswith('!--')


def parse_args(text):
    """命令列文字 → args dict（保持順序）。"""
    args = {}
    last = None          # 上一個還沒拿到值的選項
    for tok in _tokenize(text):
        if _is_option(tok):
            remove = tok.startswith('!')
            name = tok[1:] if remove else tok
            value = True
            if '=' in name:
                name, value = name.split('=', 1)
                if remove:
                    raise LaunchTextError('{}: "!" removes an option, it takes no value.'.format(tok))
            if len(name) <= 2:
                raise LaunchTextError('"{}" is not an option name.'.format(tok))
            args[name] = None if remove else value
            last = None if (remove or value is not True) else name
        elif last is not None:
            args[last] = tok
            last = None
        else:
            prev = list(args)[-1] if args else None
            if prev and args[prev] not in (True, None):
                raise LaunchTextError(
                    '{} takes one value here; "{}" is extra.\n'
                    'Options that take several values are not supported.'.format(prev, tok))
            raise LaunchTextError('"{}" is not an option. Options start with --.'.format(tok))
    return args


def _quote(value):
    s = str(value)
    if not s or any(c.isspace() for c in s):
        return '"{}"'.format(s)
    return s


def format_args(args):
    parts = []
    for key, value in (args or {}).items():
        if value is None:
            parts.append('!' + key)
        elif value is True:
            parts.append(key)
        else:
            parts.append('{} {}'.format(key, _quote(value)))
    return ' '.join(parts)


def parse_env(text):
    env = {}
    for n, raw in enumerate((text or '').splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith('#'):
            continue
        if line.startswith('!'):
            key = line[1:].strip()
            if not key or '=' in key:
                raise LaunchTextError('Line {}: use !NAME to remove a variable.'.format(n))
            env[key] = None
            continue
        if '=' not in line:
            raise LaunchTextError('Line {}: use NAME=VALUE.'.format(n))
        key, value = line.split('=', 1)
        key = key.strip()
        if not key:
            raise LaunchTextError('Line {}: the variable name is empty.'.format(n))
        env[key] = value
    return env


def format_env(env):
    return '\n'.join('!' + k if v is None else '{}={}'.format(k, v) for k, v in (env or {}).items())


def _shared_keys(default):
    return ([('args', k) for k in (default.get('args') or {})]
            + [('env', k) for k in (default.get('env') or {})])


def ignores_shared(default, override):
    """單台覆寫是否把共用預設的每一項都拿掉或改掉（共用預設是空的時候算否）。"""
    keys = _shared_keys(default)
    return bool(keys) and all(k in (override.get(part) or {}) for part, k in keys)


def strip_shared_removals(default, override):
    """顯示「不用共用預設」時，把為了這個目的加上的 null 拿掉，只留這台自己的設定。"""
    out = {'args': dict(override.get('args') or {}), 'env': dict(override.get('env') or {})}
    for part, k in _shared_keys(default):
        if out[part].get(k, 0) is None:
            del out[part][k]
    return out


def with_shared_removed(default, override):
    """存檔時：共用預設裡這台沒有設定的每一項都補 null（不用共用預設）。"""
    out = {'args': dict(override.get('args') or {}), 'env': dict(override.get('env') or {})}
    for part, k in _shared_keys(default):
        out[part].setdefault(k, None)
    return out
