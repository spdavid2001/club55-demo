"""Deterministic daily 6x6 Mini Sudoku puzzles (2x3 boxes, digits 1-6) for Club 55."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import random


@dataclass(frozen=True)
class MiniSudoku:
    title_es: str
    title_en: str
    subtitle_es: str
    subtitle_en: str
    grid: tuple[tuple[int, ...], ...]  # 6x6, 0 = blank cell
    solution: tuple[tuple[int, ...], ...]  # 6x6, digits 1-6


_BASE_SOLUTION: tuple[tuple[int, ...], ...] = (
    (1, 2, 3, 4, 5, 6),
    (4, 5, 6, 1, 2, 3),
    (2, 3, 1, 5, 6, 4),
    (5, 6, 4, 2, 3, 1),
    (3, 1, 2, 6, 4, 5),
    (6, 4, 5, 3, 1, 2),
)

# Each mask has 15 balanced givens (>= 2 per row and per 2x3 box) and a verified unique solution.
_UNIQUE_MASKS: tuple[tuple[str, ...], ...] = (
    ("001100", "010100", "010010", "110001", "101010", "100101"),
    ("011100", "100001", "100100", "110001", "010001", "010110"),
    ("110000", "000111", "001001", "110010", "000101", "110100"),
)


def _permute_board(
    board: list[list[int]],
    mask: list[list[bool]],
    rng: random.Random,
) -> tuple[tuple[tuple[int, ...], ...], tuple[tuple[int, ...], ...]]:
    """Apply validity- and uniqueness-preserving Sudoku symmetries."""
    digits = [1, 2, 3, 4, 5, 6]
    rng.shuffle(digits)
    digit_map = {i + 1: digits[i] for i in range(6)}

    # Permute the 3 horizontal bands (2 rows each) and rows within each band
    bands = [0, 1, 2]
    rng.shuffle(bands)
    row_order: list[int] = []
    for b in bands:
        rows_in_band = [b * 2, b * 2 + 1]
        rng.shuffle(rows_in_band)
        row_order.extend(rows_in_band)

    # Permute the 2 vertical stacks (3 cols each) and cols within each stack
    stacks = [0, 1]
    rng.shuffle(stacks)
    col_order: list[int] = []
    for s in stacks:
        cols_in_stack = [s * 3, s * 3 + 1, s * 3 + 2]
        rng.shuffle(cols_in_stack)
        col_order.extend(cols_in_stack)

    sol = tuple(
        tuple(digit_map[board[r][c]] for c in col_order)
        for r in row_order
    )
    puzzle = tuple(
        tuple(sol[ri][ci] if mask[row_order[ri]][col_order[ci]] else 0 for ci in range(6))
        for ri in range(6)
    )
    return puzzle, sol


def sudoku_for_date(day: date) -> MiniSudoku:
    """Return a deterministic, unique-solution 6x6 Mini Sudoku for the given calendar day."""
    seed = day.toordinal() * 7919 + 55
    rng = random.Random(seed)
    raw_mask = _UNIQUE_MASKS[day.toordinal() % len(_UNIQUE_MASKS)]
    board = [list(r) for r in _BASE_SOLUTION]
    mask = [[ch == "1" for ch in row] for row in raw_mask]
    grid, solution = _permute_board(board, mask, rng)
    return MiniSudoku(
        title_es="MINI SUDOKU (1-6)",
        title_en="MINI SUDOKU (1-6)",
        subtitle_es="Llena cada fila, columna y bloque 2x3 del 1 al 6.",
        subtitle_en="Fill each row, column, and 2x3 box with 1 to 6.",
        grid=grid,
        solution=solution,
    )
