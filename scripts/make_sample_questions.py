"""Regenerate the public sample CSV with a fixed seed."""

import csv
import random
import re
from pathlib import Path
from statistics import mean, pstdev

from ghostpaper.bank.csvbank import HEADER, SAMPLE_QUESTIONS

# Each question uses two chosen facts. The formula is independent of the shuffled choice order.
FAMILIES = (
    (
        (
            "A jacket costs {a} dollars before a {b}% discount. How many dollars is the discount?",
            range(25, 126, 25),
            range(8, 41, 4),
            lambda a, b: a * b // 100,
        ),
        (
            "A theatre sells {a} adult tickets and {b} child tickets. How many tickets are sold?",
            range(38, 95),
            range(11, 33),
            lambda a, b: a + b,
        ),
        (
            "A school buys {a} cartons of pencils, each with {b} pencils. How many pencils arrive?",
            range(4, 29),
            range(6, 25),
            lambda a, b: a * b,
        ),
        (
            "A baker makes {a} trays of {b} rolls and sets aside one full tray. How many rolls are left?",
            range(4, 18),
            range(6, 25),
            lambda a, b: (a - 1) * b,
        ),
    ),
    (
        (
            "A bottle contains {a} litres and a cup adds {b} millilitres. How many millilitres are "
            "there in all?",
            range(1, 9),
            range(50, 975, 25),
            lambda a, b: a * 1000 + b,
        ),
        (
            "One walking route is {a} kilometres long. A detour adds {b} metres. What is the total in "
            "metres?",
            range(1, 14),
            range(55, 946, 45),
            lambda a, b: a * 1000 + b,
        ),
        (
            "A film lasts {a} minutes and {b} seconds. What is its duration in seconds?",
            range(65, 125),
            range(5, 55),
            lambda a, b: a * 60 + b,
        ),
        (
            "A parcel weighs {a} kilograms plus {b} grams. What is its mass in grams?",
            range(2, 16),
            range(35, 950, 35),
            lambda a, b: a * 1000 + b,
        ),
    ),
    (
        (
            "A cyclist holds a speed of {a} metres per second for {b} seconds. How far do they travel "
            "in metres?",
            range(3, 14),
            range(11, 66),
            lambda a, b: a * b,
        ),
        (
            "A {a}-kilogram cart accelerates at {b} metres per second squared. What is the net force "
            "in newtons?",
            range(2, 34),
            range(2, 10),
            lambda a, b: a * b,
        ),
        (
            "A {a}-newton force moves a box {b} metres in the direction of the force. How much work "
            "is done in joules?",
            range(7, 65),
            range(3, 15),
            lambda a, b: a * b,
        ),
        (
            "A current of {a} amperes flows for {b} seconds. How much charge passes in coulombs?",
            range(1, 8),
            range(14, 65),
            lambda a, b: a * b,
        ),
    ),
    (
        (
            "A rectangular garden is {a} metres long and {b} metres wide. What is its area in square metres?",
            range(11, 32),
            range(4, 11),
            lambda a, b: a * b,
        ),
        (
            "A triangle has base {a} centimetres and perpendicular height {b} centimetres. What is "
            "its area in square centimetres?",
            range(8, 32, 2),
            range(3, 20),
            lambda a, b: a * b // 2,
        ),
        (
            "A rectangular photo is {a} centimetres long and {b} centimetres wide. What is its "
            "perimeter in centimetres?",
            range(18, 48),
            range(8, 18),
            lambda a, b: 2 * (a + b),
        ),
        (
            "A parallelogram has base {a} metres and perpendicular height {b} metres. What is its "
            "area in square metres?",
            range(7, 35),
            range(3, 18),
            lambda a, b: a * b,
        ),
    ),
    (
        (
            "A bag contains {a} red and {b} green counters. How many equally likely individual "
            "counters could be drawn?",
            range(3, 26),
            range(3, 24),
            lambda a, b: a + b,
        ),
        (
            "Of 100 survey responses, {a} favoured chess and {b} favoured tennis. The others favoured "
            "music. How many chose music?",
            range(16, 55),
            range(11, 35),
            lambda a, b: 100 - a - b,
        ),
        (
            "A spinner has {a} equal sectors. Each sector can be paired with any of {b} coin designs. "
            "How many pairs are possible?",
            range(3, 22),
            range(2, 12),
            lambda a, b: a * b,
        ),
        (
            "Two groups collect {a} and {b} observations, respectively. If {b} observations are "
            "repeated across the groups, how many distinct observations are there?",
            range(31, 75),
            range(5, 25),
            lambda a, b: a + b - b,
        ),
    ),
)


def sample_rows():
    rng = random.Random(7182)  # noqa: S311 - public, reproducible sample
    for topic, families in enumerate(FAMILIES):
        setters = list(range(10)) * 6
        rng.shuffle(setters)
        reserve = set(rng.sample(range(60), 12))
        inputs = [
            iter(rng.sample([(a, b) for a in left for b in right], 15)) for _, left, right, _ in families
        ]
        rows = []
        for i, setter in enumerate(setters):
            family = i % len(families)
            template, _, _, solve = families[family]
            a, b = next(inputs[family])
            correct = solve(a, b)
            step = max(1, round(correct * 0.07))
            options = [correct, correct - step, correct + step, correct + 2 * step]
            rng.shuffle(options)
            answer = "ABCD"[options.index(correct)]
            assert len(set(options)) == 4
            assert options["ABCD".index(answer)] == solve(a, b)
            question = template.format(a=a, b=b)
            rows.append(
                (
                    topic,
                    setter,
                    round(rng.gauss(0, 1), 4),
                    question,
                    *options,
                    answer,
                    ";".join(dict.fromkeys(re.findall(r"\d+", question))),
                    "yes" if i in reserve else "no",
                )
            )
        # Keep the main and reserve difficulties on the same scale within each topic.
        pools = {flag: [row[2] for row in rows if row[-1] == flag] for flag in ("yes", "no")}
        scales = {flag: (mean(pool), pstdev(pool)) for flag, pool in pools.items()}
        for row in rows:
            centre, spread = scales[row[-1]]
            yield (*row[:2], round((row[2] - centre) / spread, 4), *row[3:])


def write_sample(path: Path = SAMPLE_QUESTIONS) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(HEADER)
        writer.writerows(sample_rows())


if __name__ == "__main__":
    write_sample()
