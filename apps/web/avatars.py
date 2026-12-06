"""Zero-dependency, CSP-safe deterministic SVG cartoon geek avatar generator."""

from __future__ import annotations

import hashlib

_BG_PALETTE = (
    ("#DBEAFE", "#93C5FD"),
    ("#FCE7F3", "#F9A8D4"),
    ("#DCFCE7", "#86EFAC"),
    ("#FEF3C7", "#FCD34D"),
    ("#EDE9FE", "#C4B5FD"),
    ("#FFEDD5", "#FDBA74"),
    ("#CFFAFE", "#67E8F9"),
    ("#E2E8F0", "#94A3B8"),
    ("#E0E7FF", "#A5B4FC"),
    ("#FAE8FF", "#F0ABFC"),
)

_SKIN_TONES = (
    ("#FDE2C8", "#F3C39D"),
    ("#F8D3B0", "#E5B083"),
    ("#FCE7D6", "#E8C3A8"),
    ("#ECC19C", "#D5A177"),
    ("#D99E73", "#BE8156"),
    ("#B97A57", "#9B5E3E"),
)

_HAIR_COLORS = (
    "#1F2937",
    "#3B2F2F",
    "#5B3A29",
    "#1E3A5F",
    "#4C1D95",
    "#065F46",
    "#7C2D12",
    "#334155",
)

_SHIRT_COLORS = (
    ("#18181B", "#3F3F46"),
    ("#1D4ED8", "#3B82F6"),
    ("#047857", "#10B981"),
    ("#6D28D9", "#8B5CF6"),
    ("#B45309", "#F59E0B"),
    ("#0F766E", "#14B8A6"),
)


def _hair_svg(style: int, hair_color: str, accent: str) -> tuple[str, str]:
    """Return (back_layer_svg, front_layer_svg) for the chosen hairstyle/headgear."""
    if style == 0:
        # Neat side-parted hair
        front = (
            f'<path d="M18 29 C18 16 25 12 32 12 C40 12 46 17 46 29 '
            f'C44 23 39 20 33 21 C27 22 22 24 18 29 Z" fill="{hair_color}"/>'
        )
        return "", front
    if style == 1:
        # Curly cloud cut
        front = (
            f'<g fill="{hair_color}">'
            '<circle cx="22" cy="18" r="6"/><circle cx="32" cy="15" r="7"/>'
            '<circle cx="42" cy="18" r="6"/><circle cx="19" cy="25" r="4"/>'
            '<circle cx="45" cy="25" r="4"/>'
            "</g>"
        )
        return "", front
    if style == 2:
        # Over-ear geek headphones + short hair
        front = (
            f'<path d="M18 28 C18 17 25 13 32 13 C39 13 46 17 46 28 '
            f'C42 22 22 22 18 28 Z" fill="{hair_color}"/>'
            f'<path d="M15 31 V26 C15 16 22 10 32 10 C42 10 49 16 49 26 V31" '
            f'fill="none" stroke="#18181B" stroke-width="3" stroke-linecap="round"/>'
            f'<rect x="12" y="27" width="5" height="10" rx="2.5" fill="{accent}"/>'
            f'<rect x="47" y="27" width="5" height="10" rx="2.5" fill="{accent}"/>'
        )
        return "", front
    if style == 3:
        # Knit geek beanie
        front = (
            f'<path d="M17 26 C17 15 24 10 32 10 C40 10 47 15 47 26 Z" fill="{accent}"/>'
            '<rect x="16" y="22" width="32" height="5.5" rx="2.5" fill="#18181B" opacity="0.88"/>'
            f'<circle cx="32" cy="9.5" r="3" fill="{accent}"/>'
        )
        return "", front
    if style == 4:
        # Forward street cap
        front = (
            f'<path d="M17 26 C17 16 24 12 32 12 C40 12 47 16 47 26 Z" fill="{accent}"/>'
            '<path d="M16 24 H49 C51 24 51 27 47 27 H17 Z" fill="#18181B" opacity="0.88"/>'
            f'<circle cx="32" cy="19" r="2" fill="#FFFFFF" opacity="0.85"/>'
        )
        return "", front
    if style == 5:
        # Soft shoulder bob
        back = (
            f'<path d="M15 27 C15 14 23 11 32 11 C41 11 49 14 49 27 '
            f'L50 45 C47 47 43 47 42 44 L42 35 H22 L22 44 C21 47 17 47 14 45 Z" '
            f'fill="{hair_color}"/>'
        )
        front = (
            f'<path d="M18 27 C21 20 27 18 33 19 C39 18 44 21 46 27 '
            f'C40 23 24 23 18 27 Z" fill="{hair_color}"/>'
        )
        return back, front
    if style == 6:
        # Spiky developer cut
        front = (
            f'<path d="M18 28 L17 19 L23 20 L27 11 L33 17 L39 11 L43 20 '
            f'L47 19 L46 28 C41 23 23 23 18 28 Z" fill="{hair_color}"/>'
        )
        return "", front
    # Twin buns / playful style
    back = (
        f'<circle cx="17" cy="18" r="5.5" fill="{hair_color}"/>'
        f'<circle cx="47" cy="18" r="5.5" fill="{hair_color}"/>'
    )
    front = (
        f'<path d="M18 27 C20 17 26 14 32 14 C38 14 44 17 46 27 '
        f'C40 22 24 22 18 27 Z" fill="{hair_color}"/>'
    )
    return back, front


def _expression_svg(expr: int) -> str:
    if expr == 0:
        # Bright eyes + gentle smile
        return (
            '<circle cx="26.5" cy="31" r="1.9" fill="#18181B"/>'
            '<circle cx="37.5" cy="31" r="1.9" fill="#18181B"/>'
            '<circle cx="27" cy="30.3" r="0.6" fill="#FFFFFF"/>'
            '<circle cx="38" cy="30.3" r="0.6" fill="#FFFFFF"/>'
            '<path d="M28 37.5 Q32 41 36 37.5" fill="none" stroke="#18181B" '
            'stroke-width="1.8" stroke-linecap="round"/>'
        )
    if expr == 1:
        # Playful wink
        return (
            '<circle cx="26.5" cy="31" r="1.9" fill="#18181B"/>'
            '<path d="M35.5 31.2 Q37.5 29.3 39.5 31.2" fill="none" stroke="#18181B" '
            'stroke-width="1.8" stroke-linecap="round"/>'
            '<path d="M27.5 37.5 Q32 41.5 36.5 37.5" fill="none" stroke="#18181B" '
            'stroke-width="1.8" stroke-linecap="round"/>'
        )
    if expr == 2:
        # Open happy grin
        return (
            '<circle cx="26.5" cy="30.8" r="1.8" fill="#18181B"/>'
            '<circle cx="37.5" cy="30.8" r="1.8" fill="#18181B"/>'
            '<path d="M27.5 37 H36.5 C36 40.5 28 40.5 27.5 37 Z" fill="#FFFFFF" '
            'stroke="#18181B" stroke-width="1.4" stroke-linejoin="round"/>'
        )
    if expr == 3:
        # Cheerful curved eyes
        return (
            '<path d="M24.5 31.2 Q26.5 29 28.5 31.2" fill="none" stroke="#18181B" '
            'stroke-width="1.8" stroke-linecap="round"/>'
            '<path d="M35.5 31.2 Q37.5 29 39.5 31.2" fill="none" stroke="#18181B" '
            'stroke-width="1.8" stroke-linecap="round"/>'
            '<path d="M28 37.5 Q32 41 36 37.5" fill="none" stroke="#18181B" '
            'stroke-width="1.8" stroke-linecap="round"/>'
        )
    if expr == 4:
        # Focused straight brows + slight smirk
        return (
            '<path d="M24 27.2 L29 28" stroke="#18181B" stroke-width="1.4" stroke-linecap="round"/>'
            '<path d="M35 28 L40 27.2" stroke="#18181B" stroke-width="1.4" stroke-linecap="round"/>'
            '<circle cx="26.5" cy="31.2" r="1.8" fill="#18181B"/>'
            '<circle cx="37.5" cy="31.2" r="1.8" fill="#18181B"/>'
            '<path d="M28.5 38.2 Q32.5 39.8 36 37.2" fill="none" stroke="#18181B" '
            'stroke-width="1.7" stroke-linecap="round"/>'
        )
    # Minimal calm expression
    return (
        '<circle cx="26.5" cy="31" r="1.8" fill="#18181B"/>'
        '<circle cx="37.5" cy="31" r="1.8" fill="#18181B"/>'
        '<path d="M29 38.2 H35" stroke="#18181B" stroke-width="1.7" stroke-linecap="round"/>'
    )


def _accessory_svg(acc: int) -> str:
    if acc == 1:
        # Round wire glasses
        return (
            '<g fill="none" stroke="#18181B" stroke-width="1.5">'
            '<circle cx="26.5" cy="31" r="4.5"/><circle cx="37.5" cy="31" r="4.5"/>'
            '<path d="M31 31 H33"/>'
            "</g>"
        )
    if acc == 2:
        # Square geek frames
        return (
            '<g fill="none" stroke="#18181B" stroke-width="1.7">'
            '<rect x="21.8" y="27.2" width="9.4" height="7.4" rx="2"/>'
            '<rect x="32.8" y="27.2" width="9.4" height="7.4" rx="2"/>'
            '<path d="M31.2 30.5 H32.8"/>'
            "</g>"
        )
    if acc == 3:
        # Dark sunglasses
        return (
            '<g fill="#18181B" opacity="0.92">'
            '<rect x="21.5" y="27.4" width="9.6" height="7" rx="2.4"/>'
            '<rect x="32.9" y="27.4" width="9.6" height="7" rx="2.4"/>'
            '<rect x="31" y="29.6" width="2" height="1.5"/>'
            "</g>"
        )
    if acc == 4:
        # Subtle rosy cheeks + terminal badge pin
        return (
            '<circle cx="22.8" cy="35" r="2.2" fill="#FB7185" opacity="0.32"/>'
            '<circle cx="41.2" cy="35" r="2.2" fill="#FB7185" opacity="0.32"/>'
            '<circle cx="41.5" cy="54.5" r="2.4" fill="#FACC15"/>'
        )
    return (
        '<circle cx="22.8" cy="35" r="2" fill="#FB7185" opacity="0.26"/>'
        '<circle cx="41.2" cy="35" r="2" fill="#FB7185" opacity="0.26"/>'
    )


def render_cartoon_avatar_svg(user_id: int, seed: int = 0) -> str:
    """Render a deterministic, zero-script cartoon avatar SVG for a community member."""
    digest = hashlib.sha256(f"bytemoot-avatar-v1:{int(user_id)}:{int(seed)}".encode()).digest()
    bg_a, bg_b = _BG_PALETTE[digest[0] % len(_BG_PALETTE)]
    skin, skin_shadow = _SKIN_TONES[digest[1] % len(_SKIN_TONES)]
    hair_color = _HAIR_COLORS[digest[2] % len(_HAIR_COLORS)]
    shirt, shirt_accent = _SHIRT_COLORS[digest[3] % len(_SHIRT_COLORS)]
    hair_style = digest[4] % 8
    expr = digest[5] % 6
    acc = digest[6] % 5

    hair_back, hair_front = _hair_svg(hair_style, hair_color, shirt_accent)
    expression = _expression_svg(expr)
    accessory = _accessory_svg(acc)

    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64" '
        'role="img" aria-label="Member avatar">'
        '<defs>'
        '<clipPath id="bm-clip"><rect width="64" height="64" rx="14"/></clipPath>'
        '</defs>'
        '<g clip-path="url(#bm-clip)">'
        f'<rect width="64" height="64" fill="{bg_a}"/>'
        f'<circle cx="54" cy="10" r="18" fill="{bg_b}" opacity="0.45"/>'
        f'<circle cx="8" cy="58" r="14" fill="{bg_b}" opacity="0.32"/>'
        f'{hair_back}'
        f'<path d="M13 64 C14 50 22 45 32 45 C42 45 50 50 51 64 Z" fill="{shirt}"/>'
        '<path d="M25 46 Q32 52 39 46" fill="none" stroke="#FFFFFF" stroke-width="1.6" '
        'stroke-linecap="round" opacity="0.65"/>'
        f'<rect x="28" y="40" width="8" height="8" rx="4" fill="{skin_shadow}"/>'
        f'<circle cx="18.5" cy="32.5" r="3.2" fill="{skin_shadow}"/>'
        f'<circle cx="45.5" cy="32.5" r="3.2" fill="{skin_shadow}"/>'
        f'<rect x="19" y="16" width="26" height="27" rx="13" fill="{skin}"/>'
        f'{expression}'
        f'{hair_front}'
        f'{accessory}'
        '</g>'
        '</svg>'
    )
