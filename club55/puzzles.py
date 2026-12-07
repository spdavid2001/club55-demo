"""Curated bilingual double-six domino puzzles for Club 55 daily tickets."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class DominoPuzzle:
    title_es: str
    title_en: str
    table_tiles: tuple[tuple[int, int], ...]
    hand_tile: tuple[int, int]
    question_es: str
    question_en: str
    answer_es: str
    answer_en: str


PUZZLES: tuple[DominoPuzzle, ...] = (
    DominoPuzzle(
        title_es="Contando seises",
        title_en="Counting sixes",
        table_tiles=((6, 6), (6, 4), (6, 1)),
        hand_tile=(6, 2),
        question_es="¿Cuántas fichas con seis quedan en manos de los demás?",
        question_en="How many tiles with a six are left in the other players' hands?",
        answer_es="Respuesta: 3 -> [6|0] [6|3] [6|5]",
        answer_en="Answer: 3 -> [6|0] [6|3] [6|5]",
    ),
    DominoPuzzle(
        title_es="Pista de cincos",
        title_en="Tracking fives",
        table_tiles=((5, 5), (5, 3), (5, 1), (5, 0)),
        hand_tile=(5, 4),
        question_es="¿Qué fichas con cinco faltan por salir?",
        question_en="Which tiles with a five have not been played yet?",
        answer_es="Respuesta: 2 -> [5|2] [5|6]",
        answer_en="Answer: 2 -> [5|2] [5|6]",
    ),
    DominoPuzzle(
        title_es="El cierre con blancos",
        title_en="Blocking with blanks",
        table_tiles=((0, 0), (0, 6), (0, 4), (0, 2)),
        hand_tile=(0, 3),
        question_es="¿Cuántos blancos quedan afuera?",
        question_en="How many blanks are still out on the table's other hands?",
        answer_es="Respuesta: 2 -> [0|1] [0|5]",
        answer_en="Answer: 2 -> [0|1] [0|5]",
    ),
    DominoPuzzle(
        title_es="Doble cuatro en juego",
        title_en="Double four in play",
        table_tiles=((4, 4), (4, 6), (4, 1)),
        hand_tile=(4, 0),
        question_es="¿Cuántos cuatros quedan en manos ajenas?",
        question_en="How many fours remain in the other hands?",
        answer_es="Respuesta: 3 -> [4|2] [4|3] [4|5]",
        answer_en="Answer: 3 -> [4|2] [4|3] [4|5]",
    ),
    DominoPuzzle(
        title_es="Cuenta de treses",
        title_en="Counting threes",
        table_tiles=((3, 3), (3, 6), (3, 5), (3, 2)),
        hand_tile=(3, 1),
        question_es="¿Cuáles fichas con tres faltan por caer?",
        question_en="Which tiles with a three are still unplayed?",
        answer_es="Respuesta: 2 -> [3|0] [3|4]",
        answer_en="Answer: 2 -> [3|0] [3|4]",
    ),
    DominoPuzzle(
        title_es="La tranca del dos",
        title_en="Locking the twos",
        table_tiles=((2, 2), (2, 5), (2, 4), (2, 1)),
        hand_tile=(2, 6),
        question_es="Si juegas el [2|6], ¿cuántos doses quedan afuera?",
        question_en="If you play [2|6], how many twos remain out?",
        answer_es="Respuesta: 2 -> [2|0] [2|3]",
        answer_en="Answer: 2 -> [2|0] [2|3]",
    ),
    DominoPuzzle(
        title_es="Buscando los unos",
        title_en="Hunting ones",
        table_tiles=((1, 1), (1, 6), (1, 3)),
        hand_tile=(1, 5),
        question_es="¿Cuántas fichas con uno quedan en manos de los demás?",
        question_en="How many tiles with a one are left with the other players?",
        answer_es="Respuesta: 3 -> [1|0] [1|2] [1|4]",
        answer_en="Answer: 3 -> [1|0] [1|2] [1|4]",
    ),
    DominoPuzzle(
        title_es="Suma de la mesa",
        title_en="Table pip count",
        table_tiles=((6, 5), (5, 4), (4, 3)),
        hand_tile=(6, 3),
        question_es="Si las puntas son 6 y 3 y pones [6|3], ¿cuánto suman los 4 dobles que faltan?",
        question_en="Quick math: what is the total pip sum of all 7 doubles in a set?",
        answer_es="Respuesta: 42 puntos (0+2+4+6+8+10+12)",
        answer_en="Answer: 42 pips (0+2+4+6+8+10+12)",
    ),
    DominoPuzzle(
        title_es="Último seis",
        title_en="The last six",
        table_tiles=((6, 6), (6, 5), (6, 3), (6, 2), (6, 0)),
        hand_tile=(6, 4),
        question_es="¿Qué único seis queda todavía en manos ajenas?",
        question_en="Which single six is still in another player's hand?",
        answer_es="Respuesta: 1 -> [6|1]",
        answer_en="Answer: 1 -> [6|1]",
    ),
    DominoPuzzle(
        title_es="Cincos contados",
        title_en="Fives accounted for",
        table_tiles=((5, 6), (5, 4), (5, 2)),
        hand_tile=(5, 5),
        question_es="¿Cuántos cincos quedan en manos de los demás?",
        question_en="How many fives are left in the other hands?",
        answer_es="Respuesta: 3 -> [5|0] [5|1] [5|3]",
        answer_en="Answer: 3 -> [5|0] [5|1] [5|3]",
    ),
    DominoPuzzle(
        title_es="Salida con doble seis",
        title_en="Opening double six",
        table_tiles=((6, 6), (6, 3), (3, 3), (3, 0)),
        hand_tile=(6, 0),
        question_es="Si las puntas son 6 y 0 y acuestas [6|0], ¿qué pasa con la mesa?",
        question_en="With open ends 6 and 0, if you play [6|0], what are the new ends?",
        answer_es="Respuesta: Quedan 0 y 0 (o 6 y 6) — ideal para trancar",
        answer_en="Answer: Both ends become 0 (or 6) — prime lock setup",
    ),
    DominoPuzzle(
        title_es="Cuatros sueltos",
        title_en="Loose fours",
        table_tiles=((4, 5), (4, 3), (4, 2), (4, 0)),
        hand_tile=(4, 4),
        question_es="¿Qué dos cuatros quedan todavía afuera?",
        question_en="Which two fours are still unplayed?",
        answer_es="Respuesta: 2 -> [4|1] [4|6]",
        answer_en="Answer: 2 -> [4|1] [4|6]",
    ),
)


def puzzle_for_date(day: date) -> DominoPuzzle:
    return PUZZLES[day.toordinal() % len(PUZZLES)]
