"""Draw topic-balanced papers, then improve their expected scores with swaps."""

from __future__ import annotations

import math
import random
from collections import Counter, defaultdict
from dataclasses import dataclass

from ghostpaper.bank import Bank
from ghostpaper.profile import Profile, load_profile

ABILITIES = (-1.0, 0.0, 1.0)

type Score = tuple[float, float, float]


def p_correct(ability: float, b: float) -> float:
    """Return the Rasch probability of a correct answer."""
    delta = ability - b
    if delta >= 0:
        return 1 / (1 + math.exp(-delta))
    odds = math.exp(delta)
    return odds / (1 + odds)


@dataclass
class GenConfig:
    n_papers: int | None = None
    passes: int = 3
    candidates_per_slot: int = 60
    max_attempts_per_paper: int = 20


def _subtract(left: Score, right: Score) -> Score:
    return left[0] - right[0], left[1] - right[1], left[2] - right[2]


def _add(left: Score, right: Score) -> Score:
    return left[0] + right[0], left[1] + right[1], left[2] + right[2]


def _error(base: Score, item: Score) -> float:
    x, y, z = _add(base, item)
    return x * x + y * y + z * z


class Generator:
    def __init__(
        self,
        bank: Bank,
        b_used: dict[str, float] | None = None,
        seed: int = 0,
        config: GenConfig | None = None,
        profile: Profile | None = None,
    ):
        self.profile = profile if profile is not None else load_profile()
        self.cfg = config if config is not None else GenConfig()
        self.rng = random.Random(seed)  # noqa: S311 - reproducible paper selection
        self.per_topic = self.profile.paper.per_topic
        self.setter_cap = self.profile.paper.max_per_setter
        topics = range(self.profile.bank.topics)
        self.main = [[q.qid for q in bank.by_topic(topic)] for topic in topics]
        self.reserve = [[q.qid for q in bank.by_topic(topic, reserve=True)] for topic in topics]
        self.setter = {q.qid: q.setter for q in bank.questions}
        difficulties = b_used if b_used is not None else {}
        self.vec = {
            q.qid: tuple(p_correct(a, difficulties.get(q.qid, q.b)) for a in ABILITIES)
            for q in bank.questions
        }
        if any(len(pool) < self.per_topic for pool in self.main):
            raise RuntimeError("main pool has too few questions for a topic")
        self.target = tuple(
            sum(self.per_topic * sum(self.vec[q][i] for q in pool) / len(pool) for pool in self.main)
            for i in range(len(ABILITIES))
        )

    def _residual(self, paper: list[str]) -> Score:
        return tuple(sum(self.vec[q][i] for q in paper) - t for i, t in enumerate(self.target))

    def _draw(self, pools: list[list[str]], excluded: set[str]) -> list[str] | None:
        paper, setters = [], Counter()
        for pool in pools:
            candidates = [q for q in pool if q not in excluded]
            self.rng.shuffle(candidates)
            picked = 0
            for q in candidates:
                setter = self.setter[q]
                if setters[setter] < self.setter_cap:
                    paper.append(q)
                    setters[setter] += 1
                    picked += 1
                    if picked == self.per_topic:
                        break
            if picked < self.per_topic:
                return None
        return paper

    def _can_replace(self, setters: Counter, old: str, new: str) -> bool:
        return self.setter[new] == self.setter[old] or setters[self.setter[new]] < self.setter_cap

    def _replace(self, paper: list[str], setters: Counter, pos: int, new: str) -> None:
        setters[self.setter[paper[pos]]] -= 1
        setters[self.setter[new]] += 1
        paper[pos] = new

    def _balance(self, paper: list[str]) -> None:
        vec, setter = self.vec, self.setter
        setter_cap = self.setter_cap
        selected = set(paper)
        setters = Counter(setter[q] for q in paper)
        rx, ry, rz = self._residual(paper)
        order = list(range(len(paper)))
        for _ in range(self.cfg.passes):
            self.rng.shuffle(order)
            for pos in order:
                old = paper[pos]
                old_setter = setter[old]
                ox, oy, oz = vec[old]
                bx, by, bz = rx - ox, ry - oy, rz - oz
                # Preserve the subtract-then-add rounding used to score the current question.
                x, y, z = bx + ox, by + oy, bz + oz
                best, best_error = old, x * x + y * y + z * z
                pool = self.main[pos // self.per_topic]
                for q in self.rng.sample(pool, min(len(pool), self.cfg.candidates_per_slot)):
                    if q in selected:
                        continue
                    new_setter = setter[q]
                    if new_setter != old_setter and setters[new_setter] >= setter_cap:
                        continue
                    qx, qy, qz = vec[q]
                    x, y, z = bx + qx, by + qy, bz + qz
                    error = x * x + y * y + z * z
                    if error < best_error:
                        best, best_error = q, error
                if best != old:
                    self._replace(paper, setters, pos, best)
                    selected.remove(old)
                    selected.add(best)
                    qx, qy, qz = vec[best]
                    rx, ry, rz = bx + qx, by + qy, bz + qz

    def _fix_overlap(self, paper: list[str], index: dict[str, list[int]]) -> bool:
        cap = self.profile.paper.max_pairwise_overlap
        vec, setter = self.vec, self.setter
        setter_cap = self.setter_cap
        selected = set(paper)
        setters = Counter(setter[q] for q in paper)
        overlaps = Counter(i for q in paper for i in index.get(q, ()))
        ranked_by_position: dict[tuple[int, str], list[tuple[float, str]]] = {}
        # Each accepted swap strictly decreases the sum of overlaps above the cap.
        for _ in range(200):
            offending = next((i for i, count in overlaps.items() if count > cap), None)
            if offending is None:
                return True
            best = None
            best_error = math.inf
            for pos, old in enumerate(paper):
                removed = set(index.get(old, ()))
                if offending not in removed:
                    continue
                reduction = sum(overlaps[i] > cap for i in removed)
                key = (pos, old)
                if key not in ranked_by_position:
                    ox, oy, oz = vec[old]
                    ranked: list[tuple[float, str]] = []
                    for q in self.main[pos // self.per_topic]:
                        qx, qy, qz = vec[q]
                        dx, dy, dz = qx - ox, qy - oy, qz - oz
                        error = dx * dx + dy * dy + dz * dz
                        if error < math.inf:
                            ranked.append((error, q))
                    # Stable sorting preserves pool order for ties.
                    ranked.sort(key=lambda candidate: candidate[0])
                    ranked_by_position[key] = ranked
                old_setter = setter[old]
                for error, q in ranked_by_position[key]:
                    if error >= best_error:
                        break
                    if q in selected:
                        continue
                    new_setter = setter[q]
                    if new_setter != old_setter and setters[new_setter] >= setter_cap:
                        continue
                    # A swap restores the prior count for papers that contained old.
                    increase = sum(overlaps[i] >= cap + (i in removed) for i in index.get(q, ()))
                    if increase < reduction:
                        best, best_error = (pos, q), error
                        break
            if best is None:
                return False
            pos, q = best
            old = paper[pos]
            overlaps.subtract(index.get(old, ()))
            overlaps.update(index.get(q, ()))
            self._replace(paper, setters, pos, q)
            selected.remove(old)
            selected.add(q)
        return all(count <= cap for count in overlaps.values())

    def _balance_reserve(self, papers: list[list[str]], used: set[str]) -> None:
        setters = [Counter(self.setter[q] for q in paper) for paper in papers]
        residuals = [self._residual(paper) for paper in papers]
        unused = [set(pool) - used for pool in self.reserve]
        slots = [(i, pos) for i, paper in enumerate(papers) for pos in range(len(paper))]
        for _ in range(self.cfg.passes * 4):
            changed = False
            self.rng.shuffle(slots)
            for i, pos in slots:
                old = papers[i][pos]
                topic = pos // self.per_topic
                base = _subtract(residuals[i], self.vec[old])
                best_error = _error(base, self.vec[old])
                best = None
                for q in sorted(unused[topic]):
                    if self._can_replace(setters[i], old, q):
                        error = _error(base, self.vec[q])
                        if error < best_error:
                            best, best_error = (q, None), error
                start = topic * self.per_topic
                for j, other in enumerate(papers):
                    if i == j:
                        continue
                    for other_pos in range(start, start + self.per_topic):
                        q = other[other_pos]
                        if not (
                            self._can_replace(setters[i], old, q) and self._can_replace(setters[j], q, old)
                        ):
                            continue
                        other_base = _subtract(residuals[j], self.vec[q])
                        error = (
                            _error(base, self.vec[q])
                            + _error(other_base, self.vec[old])
                            - _error(other_base, self.vec[q])
                        )
                        if error < best_error:
                            best, best_error = (q, (j, other_pos)), error
                if best is None:
                    continue
                changed = True
                q, partner = best
                if partner is None:
                    unused[topic].remove(q)
                    unused[topic].add(old)
                else:
                    j, other_pos = partner
                    residuals[j] = _add(_subtract(residuals[j], self.vec[q]), self.vec[old])
                    self._replace(papers[j], setters[j], other_pos, old)
                residuals[i] = _add(base, self.vec[q])
                self._replace(papers[i], setters[i], pos, q)
            if not changed:
                break

    def _build_contingency(self) -> list[list[str]]:
        count = self.profile.bank.reserve_per_topic // self.per_topic
        if not count:
            return []
        if any(len(pool) < count * self.per_topic for pool in self.reserve):
            raise RuntimeError("reserve pool has too few questions for disjoint contingency papers")
        best = None
        best_error = math.inf
        for _ in range(self.cfg.max_attempts_per_paper):
            papers, used = [], set()
            for _ in range(count):
                paper = self._draw(self.reserve, used)
                if paper is None:
                    break
                papers.append(paper)
                used.update(paper)
            if len(papers) != count:
                continue
            self._balance_reserve(papers, used)
            error = max(abs(value) for paper in papers for value in self._residual(paper))
            if error < best_error:
                best, best_error = papers, error
            if error * self.profile.paper.marks_each <= self.profile.paper.max_score_spread / 3:
                break
        if best is None:
            raise RuntimeError("could not build disjoint contingency papers within the retry budget")
        return best

    def build(self) -> list[dict]:
        n_main = self.cfg.n_papers if self.cfg.n_papers is not None else self.profile.centres.count
        main = []
        index = defaultdict(list)
        for i in range(n_main):
            for _ in range(self.cfg.max_attempts_per_paper):
                paper = self._draw(self.main, set())
                if paper is None:
                    continue
                self._balance(paper)
                if self._fix_overlap(paper, index):
                    break
            else:
                raise RuntimeError(f"could not build main paper P{i + 1:04d} within the retry budget")
            main.append(paper)
            for q in paper:
                index[q].append(i)
        contingency = self._build_contingency()
        return [
            {"paper_id": f"P{i:04d}", "kind": "main" if i <= n_main else "contingency", "qids": qids}
            for i, qids in enumerate(main + contingency, start=1)
        ]


def shuffle_for_candidate(
    paper: dict, bank: Bank, candidate_id: str, version: int, seed: int
) -> tuple[dict, dict]:
    """Shuffle questions and options and record how to recover the correct answers."""
    rng = random.Random(seed)  # noqa: S311 - reproducible candidate copies
    qids = list(paper["qids"])
    rng.shuffle(qids)
    items, permutations, answers = [], [], []
    for qid in qids:
        question = bank.get(qid)
        permutation = list(range(len(question.options)))
        rng.shuffle(permutation)
        items.append(
            {"qid": qid, "text": question.text, "options": [question.options[j] for j in permutation]}
        )
        permutations.append(permutation)
        answers.append("ABCD"[permutation.index(question.answer)])
    identity = {"candidate_id": candidate_id, "paper_id": paper["paper_id"], "version": version}
    return (
        {**identity, "items": items},
        {**identity, "qids": qids, "option_permutations": permutations, "answers": answers},
    )
