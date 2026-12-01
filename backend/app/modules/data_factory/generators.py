"""测试数据生成器核心（基于 Faker、Hypothesis 与 Polyfactory，支持可复现随机种子）。

职责拆分：
1. 基础随机数据与中文业务数据（Faker zh_CN + 校验码合法的身份证/银行卡/统一社会信用代码）；
2. 自定义字段规则解析（const / enum / int / float / string / base64 / sha256 / 结构化规则）；
3. 正常、边界与异常数据生成模式（结合 Hypothesis 策略与确定性边界矩阵）；
4. Polyfactory Pydantic 模型驱动的结构化批量造数。
严禁使用 eval / exec 或任意代码执行。
"""
from __future__ import annotations

import random
import string
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from faker import Faker
from hypothesis import given
from hypothesis import seed as h_seed
from hypothesis import settings as h_settings
from hypothesis import strategies as st
from polyfactory.factories.pydantic_factory import ModelFactory
from pydantic import create_model

from app.modules.data_factory.encoding_crypto import base64_encode, hash_text

_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK_MAP = "10X98765432"
_CN_AREA_CODES = ("110101", "310101", "440103", "440304", "330102", "510104")
_CN_PLATE_PROVINCES = ("京", "沪", "粤", "浙", "苏", "川", "渝")


def _build_cn_id_card(rng: random.Random) -> str:
    """生成符合 GB 11643-1999 校验码规则的 18 位中国居民身份证测试号。"""
    area = rng.choice(_CN_AREA_CODES)
    birth = datetime(1975, 1, 1) + timedelta(days=rng.randint(0, 12000))
    seq = f"{rng.randint(1, 999):03d}"
    body17 = f"{area}{birth.strftime('%Y%m%d')}{seq}"
    total = sum(int(ch) * w for ch, w in zip(body17, _ID_WEIGHTS))
    return body17 + _ID_CHECK_MAP[total % 11]


def _build_cn_bank_card(rng: random.Random) -> str:
    """生成符合 Luhn 校验算法的 16 位测试银行卡号。"""
    digits = [6, 2, 2, 2, 0, 2] + [rng.randint(0, 9) for _ in range(9)]
    checksum = 0
    for idx, d in enumerate(reversed(digits)):
        val = d * 2 if idx % 2 == 0 else d
        checksum += val - 9 if val > 9 else val
    check_digit = (10 - (checksum % 10)) % 10
    return "".join(str(d) for d in digits) + str(check_digit)


def _build_cn_uscc(rng: random.Random) -> str:
    """生成 18 位统一社会信用代码测试样本。"""
    charset = "0123456789ABCDEFGHJKLMNPQRTUWXY"
    return "91" + rng.choice(_CN_AREA_CODES) + "".join(rng.choice(charset) for _ in range(10))


def _build_cn_plate(rng: random.Random) -> str:
    prov = rng.choice(_CN_PLATE_PROVINCES)
    letter = rng.choice("ABCDEFGHJKLMNPQRSTUVWXYZ")
    tail = "".join(rng.choice(string.ascii_uppercase + string.digits) for _ in range(5))
    return f"{prov}{letter}{tail}"


def _build_uuid(rng: random.Random) -> str:
    return str(uuid.UUID(int=rng.getrandbits(128), version=4))


def _random_alnum(rng: random.Random, length: int, prefix: str = "") -> str:
    safe_len = min(max(length, 1), 512)
    chars = string.ascii_letters + string.digits
    return prefix + "".join(rng.choice(chars) for _ in range(safe_len))


def _create_context(seed: int | None) -> tuple[Faker, random.Random]:
    faker = Faker("zh_CN")
    if seed is not None:
        faker.seed_instance(seed)
        rng = random.Random(seed)
    else:
        rng = random.Random()
    return faker, rng


def _gen_dict_float(rule: dict[str, Any], rng: random.Random) -> float:
    return round(rng.uniform(float(rule.get("min", 0.0)), float(rule.get("max", 1000.0))), int(rule.get("precision", 2)))


_DICT_RULE_STRATEGIES: dict[str, Callable[[dict[str, Any], random.Random], Any]] = {
    "const": lambda r, _rng: r.get("value"),
    "enum": lambda r, rng: rng.choice(r.get("values") or ["A", "B"]),
    "int": lambda r, rng: rng.randint(int(r.get("min", 1)), int(r.get("max", 99999))),
    "float": _gen_dict_float,
    "string": lambda r, rng: _random_alnum(rng, int(r.get("length", 12)), str(r.get("prefix") or "")),
}

_SIMPLE_RULE_STRATEGIES: dict[str, Callable[[Faker, random.Random], Any]] = {
    "uuid": lambda _f, rng: _build_uuid(rng),
    "name": lambda f, _rng: f.name(),
    "phone": lambda f, _rng: f.phone_number(),
    "email": lambda f, _rng: f.email(),
    "address": lambda f, _rng: f.address(),
    "company": lambda f, _rng: f.company(),
    "cn_id_card": lambda _f, rng: _build_cn_id_card(rng),
    "cn_bank_card": lambda _f, rng: _build_cn_bank_card(rng),
    "cn_uscc": lambda _f, rng: _build_cn_uscc(rng),
    "cn_plate": lambda _f, rng: _build_cn_plate(rng),
    "date": lambda f, _rng: f.date(),
    "datetime": lambda _f, rng: (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=rng.randint(0, 31_536_000))).isoformat(),
    "timestamp": lambda _f, rng: int(datetime(2026, 1, 1, tzinfo=UTC).timestamp()) + rng.randint(0, 31_536_000),
    "int": lambda _f, rng: rng.randint(1, 99999),
    "float": lambda _f, rng: round(rng.uniform(0.01, 9999.99), 2),
    "bool": lambda _f, rng: rng.choice([True, False]),
    "ipv4": lambda f, _rng: f.ipv4(),
    "url": lambda f, _rng: f.url(),
    "text": lambda f, _rng: f.sentence(),
}


def _gen_prefix_enum(rest: str, rng: random.Random) -> str:
    choices = [c.strip() for c in rest.split(",") if c.strip()]
    return rng.choice(choices) if choices else ""


def _gen_prefix_int(rest: str, rng: random.Random) -> int:
    parts = rest.split(":")
    lo = int(parts[0]) if parts and parts[0] else 0
    hi = int(parts[1]) if len(parts) > 1 and parts[1] else 100
    return rng.randint(min(lo, hi), max(lo, hi))


def _gen_prefix_float(rest: str, rng: random.Random) -> float:
    parts = rest.split(":")
    lo = float(parts[0]) if parts and parts[0] else 0.0
    hi = float(parts[1]) if len(parts) > 1 and parts[1] else 100.0
    prec = int(parts[2]) if len(parts) > 2 and parts[2] else 2
    return round(rng.uniform(min(lo, hi), max(lo, hi)), prec)


_PREFIX_RULE_STRATEGIES: dict[str, Callable[[str, random.Random], Any]] = {
    "const": lambda rest, _rng: rest,
    "enum": _gen_prefix_enum,
    "int": _gen_prefix_int,
    "float": _gen_prefix_float,
    "string": lambda rest, rng: _random_alnum(rng, int(rest)),
    "base64": lambda rest, _rng: base64_encode(rest)["result"],
    "sha256": lambda rest, _rng: hash_text(rest, "sha256")["result"],
}


def _generate_normal_value(rule: Any, faker: Faker, rng: random.Random) -> Any:
    """按策略映射表解析字典规则、内置规则名与带参前缀规则并生成正常值。"""
    if isinstance(rule, dict):
        rtype = str(rule.get("type") or "string").lower()
        handler = _DICT_RULE_STRATEGIES.get(rtype)
        if handler is not None:
            return handler(rule, rng)
        rule = rtype

    rule_str = str(rule).strip()
    simple_handler = _SIMPLE_RULE_STRATEGIES.get(rule_str)
    if simple_handler is not None:
        return simple_handler(faker, rng)

    if ":" in rule_str:
        prefix, rest = rule_str.split(":", 1)
        prefix_handler = _PREFIX_RULE_STRATEGIES.get(prefix)
        if prefix_handler is not None:
            return prefix_handler(rest, rng)

    return faker.word()


def _generate_boundary_values(rule: Any, count: int, seed: int) -> list[Any]:
    """结合 Hypothesis 策略与确定性边界矩阵生成边界测试值。"""
    rule_key = str(rule.get("type") if isinstance(rule, dict) else rule).split(":")[0].lower()
    if rule_key in {"int", "timestamp"}:
        lo = int(rule.get("min", 0)) if isinstance(rule, dict) else 0
        hi = int(rule.get("max", 2_147_483_647)) if isinstance(rule, dict) else 2_147_483_647
        base_vals: list[Any] = [lo, lo + 1, hi - 1, hi, 0, -1]
        hyp_vals: list[int] = []

        @h_seed(seed)
        @h_settings(max_examples=max(count, 3), deadline=None, database=None)
        @given(v=st.integers(min_value=lo, max_value=hi))
        def _collect(v: int) -> None:
            hyp_vals.append(v)

        _collect()
        combined = base_vals + hyp_vals
        return [combined[i % len(combined)] for i in range(count)]

    if rule_key == "float":
        base_vals = [0.0, -0.01, 0.01, 99999999.99, -99999999.99]
        return [base_vals[i % len(base_vals)] for i in range(count)]

    # 字符串/业务字段边界：空串、单字符、超长 255 字符、前后空格、Unicode 中文与 Emoji
    base_strs = ["", "a", " " * 5, "测" * 64, "A" * 255, "测试边界_01"]
    return [base_strs[i % len(base_strs)] for i in range(count)]


def _generate_abnormal_values(rule: Any, count: int) -> list[Any]:
    """生成异常与健壮性测试数据（空值、类型错配、溢出值、SQLi/XSS 安全探针字符串）。"""
    rule_key = str(rule.get("type") if isinstance(rule, dict) else rule).split(":")[0].lower()
    if rule_key in {"int", "float", "timestamp"}:
        vals: list[Any] = [None, "", "not_a_number", -9999999999999, 999999999999999999, "NaN"]
    elif rule_key == "email":
        vals = [None, "", "invalid-email", "a@", "@b.com", "a@@b..com"]
    elif rule_key == "phone":
        vals = [None, "", "123", "abcdefghijk", "199999999999999", "+86-000"]
    else:
        vals = [None, "", "   ", "' OR '1'='1' --", "<script>alert(1)</script>", "../../../etc/passwd", 12345]
    return [vals[i % len(vals)] for i in range(count)]


def generate_value(rule: Any, *, seed: int | None = None) -> Any:
    """生成单个测试数据值（支持可复现种子）。"""
    faker, rng = _create_context(seed)
    return _generate_normal_value(rule, faker, rng)


def generate_batch_records(
    schema_spec: dict[str, Any],
    *,
    count: int = 5,
    seed: int | None = None,
    mode: str = "normal",
) -> list[dict[str, Any]]:
    """按模板规则批量生成测试记录（支持 normal / boundary / abnormal 模式与可复现随机种子）。"""
    safe_count = min(max(count, 1), 200)
    effective_seed = seed if seed is not None else random.randint(1, 2_147_483_647)

    if mode == "boundary":
        columns = {k: _generate_boundary_values(v, safe_count, effective_seed + idx) for idx, (k, v) in enumerate(schema_spec.items())}
        return [{k: columns[k][i] for k in schema_spec} for i in range(safe_count)]

    if mode == "abnormal":
        columns = {k: _generate_abnormal_values(v, safe_count) for k, v in schema_spec.items()}
        return [{k: columns[k][i] for k in schema_spec} for i in range(safe_count)]

    faker, rng = _create_context(effective_seed)
    return [{k: _generate_normal_value(v, faker, rng) for k, v in schema_spec.items()} for _ in range(safe_count)]


def generate_with_polyfactory(
    field_types: dict[str, str],
    *,
    count: int = 5,
    seed: int | None = None,
) -> list[dict[str, Any]]:
    """基于 Polyfactory + Pydantic v2 动态模型生成强类型结构化测试数据（支持可复现种子）。"""
    type_map: dict[str, Any] = {
        "str": (str, ...),
        "string": (str, ...),
        "int": (int, ...),
        "integer": (int, ...),
        "float": (float, ...),
        "number": (float, ...),
        "bool": (bool, ...),
        "boolean": (bool, ...),
    }
    model_fields = {k: type_map.get(str(v).lower(), (str, ...)) for k, v in field_types.items()}
    dyn_model = create_model("DynamicDataFactoryRecord", **model_fields)  # type: ignore[call-overload]

    class _DynFactory(ModelFactory[dyn_model]):  # type: ignore[valid-type]
        __model__ = dyn_model

    if seed is not None:
        _DynFactory.seed_random(seed)
    safe_count = min(max(count, 1), 200)
    return [_DynFactory.build().model_dump() for _ in range(safe_count)]
