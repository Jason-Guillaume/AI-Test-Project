# 开源组件 PoC 实测日志（api_testing / mocking / data_factory）

- **执行脚本**：[poc_api_mock_datafactory_oss.py](../../backend/scripts/poc_api_mock_datafactory_oss.py)
- **执行命令**：`cd backend && .venv/bin/python scripts/poc_api_mock_datafactory_oss.py`
- **运行环境**：Python 3.14.5（macOS Darwin）
- **结果**：12/12 全部通过（exit code 0）

```json
{
  "httpx": {
    "version": "0.29.0",
    "status_get": 200,
    "status_post": 201,
    "elapsed_ms": 32.39,
    "passed": true
  },
  "schemathesis": {
    "version": "4.34.4",
    "positive_validated": 6,
    "negative_executed": 4,
    "curl_reproducer_sample": "curl -X GET 'http://127.0.0.1:53815/items?limit=1'",
    "passed": true
  },
  "hypothesis": {
    "reproducible_seed_match": true,
    "samples": [
      0,
      278,
      -91,
      -999,
      104
    ],
    "passed": true
  },
  "jsonschema": {
    "version": "4.26.0",
    "invalid_caught": true,
    "passed": true
  },
  "jsonpath_ng": {
    "matched": [
      "demo"
    ],
    "passed": true
  },
  "bruno": {
    "adoption": "CUSTOM_PARSER_NO_NODE_RUNTIME",
    "bru_detected": true,
    "passed": true
  },
  "faker": {
    "seed_match": true,
    "sample_name": "卢梅",
    "sample_phone": "18634962516",
    "passed": true
  },
  "polyfactory": {
    "seed_match": true,
    "sample": {
      "order_no": "lxtorNVVGupZWJUfMWaH",
      "amount": -627559755.280374,
      "currency": "fIkAQQEbFDdCoOzCiwlD",
      "quantity": 1449
    },
    "passed": true
  },
  "factory_boy": {
    "sample": {
      "username": "wbradley",
      "email": "edwardcarroll@example.net"
    },
    "adoption": "EVALUATED_NOT_PRIMARY_USE_POLYFACTORY_AND_FAKER",
    "passed": true
  },
  "wiremock": {
    "adoption": "OPTIONAL_SERVICE_ADAPTER_WITH_UNIFIED_DB_RULE_ENGINE",
    "mapping_valid": true,
    "passed": true
  },
  "respx": {
    "adoption": "UNIT_TEST_DOUBLE_ONLY",
    "status_code": 200,
    "body": {
      "pong": true
    },
    "passed": true
  },
  "geniusqa": {
    "adoption": "REPLACED_BY_FAKER_HYPOTHESIS_POLYFACTORY_AND_STDLIB",
    "reason": "移除 4007 行冗余工具代码（含 952 行 random_tools.py），消除重复造轮子与高维护成本",
    "passed": true
  }
}
```
