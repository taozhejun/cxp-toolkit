"""Per-model OMRON PLC memory map and address validation.

Bounds for CP1E, CP1H, CP2E and CJ2M are verified against official manuals
(W472/W474, W450/W451, W483, W614) and native CX-Programmer 9.73 F7 probes.
"""
from __future__ import annotations

import re

# Standard OMRON auxiliary/system bit flags valid as read-only contacts.
SYSTEM_FLAGS = frozenset({
    'P_On', 'P_Off',
    'P_CY', 'P_ER', 'P_EQ', 'P_OF', 'P_UF', 'P_N', 'P_AER',
    'P_GE', 'P_GT', 'P_LE', 'P_LT', 'P_NE',
    'P_First_Cycle', 'P_First_Cycle_Task', 'P_Step',
    'P_0_02s', 'P_0_1s', 'P_0_2s', 'P_1s', 'P_1min',
})

# Memory area upper bounds (inclusive) per CPU model.
# Note: h_max is the user-addressable Holding area; H512-H1535 is reserved for
# FB instances on models that support function blocks.
MODEL_MEMORY = {
    'CJ2M/CPU35': dict(
        cio_max=6143, w_max=511, h_max=511, d_max=32767,
        a_max=1471, a_ro_max=447, t_max=4095, c_max=4095,
        em_banks=4, em_max=32767, ir_dr=True,
        fb_supported=True, fb_inout_supported=True, fb_string_supported=True,
        fb_lreal_supported=True,
        default_fb_memory=dict(t_base=3072, t_size=1024, c_base=3072, c_size=1024,
                               h_base=512, h_size=896, h_ret_base=1408, h_ret_size=128,
                               stack_start='E0_0', stack_words=1472, stack_bits=64),
    ),
    'CP1H/X': dict(
        cio_max=6143, w_max=511, h_max=511, d_max=32767,
        a_max=959, a_ro_max=447, t_max=4095, c_max=4095,
        em_banks=0, em_max=0, ir_dr=True,
        fb_supported=True, fb_inout_supported=False, fb_string_supported=False,
        fb_lreal_supported=False,
        default_fb_memory=dict(t_base=3072, t_size=1024, c_base=3072, c_size=1024,
                               h_base=512, h_size=896, h_ret_base=1408, h_ret_size=128,
                               stack_start='D0', stack_words=1472, stack_bits=64),
    ),
    'CP1H/XA': dict(
        cio_max=6143, w_max=511, h_max=511, d_max=32767,
        a_max=959, a_ro_max=447, t_max=4095, c_max=4095,
        em_banks=0, em_max=0, ir_dr=True,
        fb_supported=True, fb_inout_supported=False, fb_string_supported=False,
        fb_lreal_supported=False,
        default_fb_memory=dict(t_base=3072, t_size=1024, c_base=3072, c_size=1024,
                               h_base=512, h_size=896, h_ret_base=1408, h_ret_size=128,
                               stack_start='D0', stack_words=1472, stack_bits=64),
    ),
    'CP1H/Y': dict(
        cio_max=6143, w_max=511, h_max=511, d_max=32767,
        a_max=959, a_ro_max=447, t_max=4095, c_max=4095,
        em_banks=0, em_max=0, ir_dr=True,
        fb_supported=True, fb_inout_supported=False, fb_string_supported=False,
        fb_lreal_supported=False,
        default_fb_memory=dict(t_base=3072, t_size=1024, c_base=3072, c_size=1024,
                               h_base=512, h_size=896, h_ret_base=1408, h_ret_size=128,
                               stack_start='D0', stack_words=1472, stack_bits=64),
    ),
    'CP2E/E': dict(
        cio_max=255, w_max=127, h_max=127, d_max=4095,
        a_max=959, a_ro_max=447, t_max=511, c_max=511,
        em_banks=0, em_max=0, ir_dr=False,
        fb_supported=True, fb_inout_supported=False, fb_string_supported=False,
        fb_lreal_supported=False,
        default_fb_memory=dict(t_base=256, t_size=256, c_base=256, c_size=256,
                               h_base=512, h_size=896, h_ret_base=1408, h_ret_size=128,
                               stack_start='D0', stack_words=1472, stack_bits=64),
    ),
    'CP2E/S': dict(
        cio_max=255, w_max=127, h_max=127, d_max=8191,
        a_max=959, a_ro_max=447, t_max=511, c_max=511,
        em_banks=0, em_max=0, ir_dr=False,
        fb_supported=True, fb_inout_supported=False, fb_string_supported=False,
        fb_lreal_supported=False,
        default_fb_memory=dict(t_base=256, t_size=256, c_base=256, c_size=256,
                               h_base=512, h_size=896, h_ret_base=1408, h_ret_size=128,
                               stack_start='D0', stack_words=1472, stack_bits=64),
    ),
    'CP2E-N/N': dict(
        cio_max=255, w_max=127, h_max=127, d_max=16383,
        a_max=959, a_ro_max=447, t_max=511, c_max=511,
        em_banks=0, em_max=0, ir_dr=False,
        fb_supported=True, fb_inout_supported=False, fb_string_supported=False,
        fb_lreal_supported=False,
        default_fb_memory=dict(t_base=256, t_size=256, c_base=256, c_size=256,
                               h_base=512, h_size=896, h_ret_base=1408, h_ret_size=128,
                               stack_start='D0', stack_words=1472, stack_bits=64),
    ),
    'CP1E/N40': dict(
        cio_max=255, w_max=99, h_max=49, d_max=8191,
        a_max=753, a_ro_max=447, t_max=255, c_max=255,
        em_banks=0, em_max=0, ir_dr=False,
        fb_supported=False, fb_inout_supported=False, fb_string_supported=False,
        fb_lreal_supported=False,
        default_fb_memory=None,
    ),
    'CP1E/N60': dict(
        cio_max=255, w_max=99, h_max=49, d_max=8191,
        a_max=753, a_ro_max=447, t_max=255, c_max=255,
        em_banks=0, em_max=0, ir_dr=False,
        fb_supported=False, fb_inout_supported=False, fb_string_supported=False,
        fb_lreal_supported=False,
        default_fb_memory=None,
    ),
}

DEFAULT_MODEL = 'CJ2M/CPU35'

_RE_CIO_BIT = re.compile(r'^(0|[1-9][0-9]{0,3})\.(0[0-9]|1[0-5])$')
_RE_PREF_BIT = re.compile(r'^([WHA])(0|[1-9][0-9]{0,3})\.(0[0-9]|1[0-5])$')
_RE_EM_BIT = re.compile(r'^E([0-9A-F])_(0|[1-9][0-9]{0,4})\.(0[0-9]|1[0-5])$')
_RE_TC = re.compile(r'^([TC])([0-9]{4})$')

_RE_DM_WORD = re.compile(r'^D(0|[1-9][0-9]{0,4})$')
_RE_PREF_WORD = re.compile(r'^([WHA])(0|[1-9][0-9]{0,3})$')
_RE_CIO_WORD = re.compile(r'^CIO(0|[1-9][0-9]{0,3})$')
_RE_EM_WORD = re.compile(r'^E([0-9A-F])_(0|[1-9][0-9]{0,4})$')
_RE_INDIRECT = re.compile(r'^([*@])D(0|[1-9][0-9]{0,4})$')
_RE_IR_DR = re.compile(r'^(?:IR|DR)(0|[1-9]|1[0-5])$')


def normalize_model(model: str | tuple[str, str] | None) -> str:
    if model is None:
        return DEFAULT_MODEL
    if isinstance(model, tuple) and len(model) == 2:
        return f'{model[0]}/{model[1]}'
    if isinstance(model, str):
        return model
    raise ValueError(f'Invalid model specifier: {model!r}')


def get_memory_profile(model: str | tuple[str, str] | None = None) -> dict:
    key = normalize_model(model)
    if key not in MODEL_MEMORY:
        raise ValueError(f'Unsupported PLC model for memory validation: {key!r}')
    return MODEL_MEMORY[key]


def parse_bit_address(address: str):
    """Return (area, bank_or_none, word, bit) or None if not a bit address."""
    if not isinstance(address, str):
        return None
    m = _RE_CIO_BIT.fullmatch(address)
    if m:
        return ('CIO', None, int(m[1]), int(m[2]))
    m = _RE_PREF_BIT.fullmatch(address)
    if m:
        return (m[1], None, int(m[2]), int(m[3]))
    m = _RE_EM_BIT.fullmatch(address)
    if m:
        return ('E', int(m[1], 16), int(m[2]), int(m[3]))
    return None


def parse_word_address(address: str):
    """Return (area, bank_or_none, word) or None if not a direct word address."""
    if not isinstance(address, str):
        return None
    m = _RE_DM_WORD.fullmatch(address)
    if m:
        return ('D', None, int(m[1]))
    m = _RE_PREF_WORD.fullmatch(address)
    if m:
        return (m[1], None, int(m[2]))
    m = _RE_CIO_WORD.fullmatch(address)
    if m:
        return ('CIO', None, int(m[1]))
    m = _RE_EM_WORD.fullmatch(address)
    if m:
        return ('E', int(m[1], 16), int(m[2]))
    return None


def _check_area_word(area: str, bank: int | None, word: int, profile: dict,
                     *, writable: bool = False, model_name: str = DEFAULT_MODEL):
    if area == 'CIO':
        if not 0 <= word <= profile['cio_max']:
            raise ValueError(f'CIO address {word} out of range 0..{profile["cio_max"]} for {model_name}')
    elif area == 'W':
        if not 0 <= word <= profile['w_max']:
            raise ValueError(f'W address W{word} out of range W0..W{profile["w_max"]} for {model_name}')
    elif area == 'H':
        if not 0 <= word <= profile['h_max']:
            raise ValueError(f'H address H{word} out of range H0..H{profile["h_max"]} for {model_name}')
    elif area == 'A':
        if not 0 <= word <= profile['a_max']:
            raise ValueError(f'A address A{word} out of range A0..A{profile["a_max"]} for {model_name}')
        if writable and word <= profile['a_ro_max']:
            raise ValueError(f'A address A{word} is in the read-only system area A0..A{profile["a_ro_max"]}')
    elif area == 'D':
        if not 0 <= word <= profile['d_max']:
            raise ValueError(f'D address D{word} out of range D0..D{profile["d_max"]} for {model_name}')
    elif area == 'E':
        if profile['em_banks'] <= 0 or bank is None or bank >= profile['em_banks']:
            raise ValueError(f'EM bank E{bank:X} is not available on {model_name}')
        if not 0 <= word <= profile['em_max']:
            raise ValueError(f'EM address E{bank:X}_{word} out of range 0..{profile["em_max"]} for {model_name}')
    else:
        raise ValueError(f'Unsupported memory area: {area!r}')


def validate_bit_address(address: str, model: str | tuple[str, str] | None = None,
                         *, writable: bool = False) -> None:
    """Validate a bit address in CIO, W, H, A, or EM for the target PLC model."""
    model_name = normalize_model(model)
    profile = get_memory_profile(model_name)
    parsed = parse_bit_address(address)
    if parsed is None:
        raise ValueError(f'Invalid bit address (expected CIO/W/H/A/EM bit): {address!r}')
    area, bank, word, _ = parsed
    _check_area_word(area, bank, word, profile, writable=writable, model_name=model_name)


def validate_contact_address(address: str, model: str | tuple[str, str] | None = None) -> None:
    """Validate a read-only contact operand (system flag, T/C bit, or CIO/W/H/A/EM bit)."""
    if address in SYSTEM_FLAGS:
        return
    model_name = normalize_model(model)
    profile = get_memory_profile(model_name)
    if isinstance(address, str):
        tc = _RE_TC.fullmatch(address)
        if tc:
            limit = profile['t_max'] if tc[1] == 'T' else profile['c_max']
            if int(tc[2]) <= limit:
                return
            raise ValueError(f'{tc[1]} address {address} exceeds {tc[1]}{limit:04d} for {model_name}')
    validate_bit_address(address, model_name, writable=False)


def is_word_address(address: str, model: str | tuple[str, str] | None = None,
                    *, writable: bool = False) -> bool:
    parsed = parse_word_address(address)
    if parsed is None:
        return False
    try:
        model_name = normalize_model(model)
        profile = get_memory_profile(model_name)
        area, bank, word = parsed
        _check_area_word(area, bank, word, profile, writable=writable, model_name=model_name)
        return True
    except ValueError:
        return False


def validate_word_address(address: str, model: str | tuple[str, str] | None = None,
                          *, writable: bool = False) -> None:
    model_name = normalize_model(model)
    profile = get_memory_profile(model_name)
    parsed = parse_word_address(address)
    if parsed is None:
        raise ValueError(f'Invalid word address (expected D/W/H/A/CIO/EM word): {address!r}')
    area, bank, word = parsed
    _check_area_word(area, bank, word, profile, writable=writable, model_name=model_name)


def is_indirect_word(address: str, model: str | tuple[str, str] | None = None) -> bool:
    if not isinstance(address, str):
        return False
    m = _RE_INDIRECT.fullmatch(address)
    if not m:
        return False
    profile = get_memory_profile(model)
    return int(m[2]) <= profile['d_max']


def is_tc_address(address: str, model: str | tuple[str, str] | None = None) -> bool:
    if not isinstance(address, str):
        return False
    m = _RE_TC.fullmatch(address)
    if not m:
        return False
    profile = get_memory_profile(model)
    limit = profile['t_max'] if m[1] == 'T' else profile['c_max']
    return int(m[2]) <= limit


def is_ir_dr(address: str, model: str | tuple[str, str] | None = None) -> bool:
    if not isinstance(address, str) or not _RE_IR_DR.fullmatch(address):
        return False
    return bool(get_memory_profile(model)['ir_dr'])


def word_span(address: str, words: int, model: str | tuple[str, str] | None = None,
              *, writable: bool = False) -> list[str]:
    """Return canonical list of consecutive word addresses and verify upper bound."""
    model_name = normalize_model(model)
    profile = get_memory_profile(model_name)
    parsed = parse_word_address(address)
    if parsed is None:
        raise ValueError(f'{words}-word operand must be a valid word address: {address!r}')
    area, bank, start = parsed
    if words < 1:
        raise ValueError('word count must be positive')
    _check_area_word(area, bank, start, profile, writable=writable, model_name=model_name)
    _check_area_word(area, bank, start + words - 1, profile, writable=writable, model_name=model_name)
    if area == 'CIO':
        return [f'CIO{start + offset}' for offset in range(words)]
    if area == 'E':
        return [f'E{bank:X}_{start + offset}' for offset in range(words)]
    return [f'{area}{start + offset}' for offset in range(words)]


def format_mnemonic_operand(address: str) -> str:
    """Convert JSON-safe canonical address into native CX-Programmer mnemonic syntax.

    Specifically converts 'CIO100' -> '100', leaving D/W/H/A/E/T/C/bit/constants intact.
    """
    if isinstance(address, str):
        m = _RE_CIO_WORD.fullmatch(address)
        if m:
            return m[1]
    return address


def format_symbol_address(address: str) -> str:
    """Format an address for CX-Programmer VariableList rows."""
    return format_mnemonic_operand(address)


def check_operand_for_model(token: str, model: str) -> tuple[bool, str | None]:
    """Check whether a mnemonic operand token is within the target model's memory bounds.

    Ignores constants (#..., &..., +..., -...), bare integers, symbolic names, and
    keywords; only validates concrete memory-area operands.
    """
    if not isinstance(token, str) or not token:
        return True, None
    if token.startswith(('#', '&', '+', '-')) or token in SYSTEM_FLAGS:
        return True, None
    if model not in MODEL_MEMORY:
        return True, None
    profile = MODEL_MEMORY[model]
    if _RE_CIO_BIT.fullmatch(token) or _RE_PREF_BIT.fullmatch(token) or _RE_EM_BIT.fullmatch(token):
        try:
            validate_bit_address(token, model)
            return True, None
        except ValueError as err:
            return False, str(err)
    if _RE_TC.fullmatch(token):
        try:
            validate_contact_address(token, model)
            return True, None
        except ValueError as err:
            return False, str(err)
    if _RE_DM_WORD.fullmatch(token) or _RE_PREF_WORD.fullmatch(token) or _RE_EM_WORD.fullmatch(token) or _RE_CIO_WORD.fullmatch(token):
        try:
            validate_word_address(token, model)
            return True, None
        except ValueError as err:
            return False, str(err)
    m = _RE_INDIRECT.fullmatch(token)
    if m:
        if int(m[2]) > profile['d_max']:
            return False, f'Indirect operand {token} exceeds D{profile["d_max"]} for {model}'
        return True, None
    if _RE_IR_DR.fullmatch(token) and not profile['ir_dr']:
        return False, f'Index/data register {token} is not available on {model}'
    return True, None
