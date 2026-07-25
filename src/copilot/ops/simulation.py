"""Deterministic fixture cluster used when no real backend is reachable.

The scenario is intentionally the same failure described in
``corpus/rcas/2024-11-payments-api-oom.md``: ``payments-api`` restarting with
OOMKilled after a memory-limit regression. That coupling is what makes the demo
meaningful - retrieval finds the runbook, the read-only tools return evidence
that matches it, and the answer can be checked against both.
"""

from __future__ import annotations

from typing import Any

CLUSTER: dict[str, dict[str, Any]] = {
    "payments": {
        "deployments": {
            "payments-api": {
                "replicas": {"desired": 6, "ready": 3, "updated": 6, "available": 3},
                "image": "registry.internal/payments-api:2024.11.3",
                "resources": {"requests": {"cpu": "250m", "memory": "512Mi"}, "limits": {"cpu": "1", "memory": "768Mi"}},
                "conditions": [
                    {"type": "Available", "status": "False", "reason": "MinimumReplicasUnavailable"},
                    {"type": "Progressing", "status": "False", "reason": "ProgressDeadlineExceeded"},
                ],
                "rollout_history": [
                    {"revision": 41, "image": "registry.internal/payments-api:2024.11.2", "healthy": True},
                    {"revision": 42, "image": "registry.internal/payments-api:2024.11.3", "healthy": False},
                ],
            },
            "payments-worker": {
                "replicas": {"desired": 4, "ready": 4, "updated": 4, "available": 4},
                "image": "registry.internal/payments-worker:2024.11.1",
                "resources": {"requests": {"cpu": "500m", "memory": "1Gi"}, "limits": {"cpu": "2", "memory": "2Gi"}},
                "conditions": [{"type": "Available", "status": "True", "reason": "MinimumReplicasAvailable"}],
                "rollout_history": [{"revision": 18, "image": "registry.internal/payments-worker:2024.11.1", "healthy": True}],
            },
        },
        "pods": [
            {
                "name": "payments-api-7d9f8c6b4-2xk9p",
                "status": "CrashLoopBackOff",
                "ready": "0/1",
                "restarts": 7,
                "age": "23m",
                "node": "ip-10-42-3-17",
                "last_state": {"terminated": {"reason": "OOMKilled", "exit_code": 137}},
                "cpu": "180m",
                "memory": "762Mi",
            },
            {
                "name": "payments-api-7d9f8c6b4-9wlqz",
                "status": "CrashLoopBackOff",
                "ready": "0/1",
                "restarts": 6,
                "age": "23m",
                "node": "ip-10-42-4-88",
                "last_state": {"terminated": {"reason": "OOMKilled", "exit_code": 137}},
                "cpu": "205m",
                "memory": "759Mi",
            },
            {
                "name": "payments-api-7d9f8c6b4-mm4bt",
                "status": "Running",
                "ready": "1/1",
                "restarts": 2,
                "age": "23m",
                "node": "ip-10-42-3-17",
                "last_state": {"terminated": {"reason": "OOMKilled", "exit_code": 137}},
                "cpu": "240m",
                "memory": "701Mi",
            },
            {
                "name": "payments-worker-5c8b47d9f-4rt2n",
                "status": "Running",
                "ready": "1/1",
                "restarts": 0,
                "age": "6d",
                "node": "ip-10-42-5-21",
                "last_state": {},
                "cpu": "410m",
                "memory": "1.1Gi",
            },
        ],
        "events": [
            {
                "last_seen": "31s",
                "type": "Warning",
                "reason": "BackOff",
                "object": "pod/payments-api-7d9f8c6b4-2xk9p",
                "message": "Back-off restarting failed container api in pod payments-api-7d9f8c6b4-2xk9p",
            },
            {
                "last_seen": "2m",
                "type": "Warning",
                "reason": "Unhealthy",
                "object": "pod/payments-api-7d9f8c6b4-9wlqz",
                "message": "Liveness probe failed: HTTP probe failed with statuscode: 503",
            },
            {
                "last_seen": "4m",
                "type": "Warning",
                "reason": "OOMKilling",
                "object": "node/ip-10-42-3-17",
                "message": "Memory cgroup out of memory: Killed process 1 (payments-api) total-vm:2411480kB",
            },
            {
                "last_seen": "21m",
                "type": "Normal",
                "reason": "ScalingReplicaSet",
                "object": "deployment/payments-api",
                "message": "Scaled up replica set payments-api-7d9f8c6b4 to 6",
            },
        ],
        "logs": {
            "payments-api-7d9f8c6b4-2xk9p": """2024-11-18T02:41:07Z INFO  starting payments-api build=2024.11.3 commit=8f1c2ad
2024-11-18T02:41:08Z INFO  connected to postgres host=payments-db.internal pool_max=40
2024-11-18T02:41:09Z INFO  warming settlement cache entries=250000 ttl=24h
2024-11-18T02:41:22Z WARN  gc pause p99=412ms heap_in_use=684Mi limit=768Mi
2024-11-18T02:41:34Z WARN  settlement cache exceeded soft budget used=712Mi budget=512Mi
2024-11-18T02:41:41Z ERROR http handler timeout route=/v1/settlements duration=30.0s
2024-11-18T02:41:44Z WARN  heap_in_use=755Mi limit=768Mi evictions=0
<container terminated: OOMKilled, exit code 137>""",
            "payments-api-7d9f8c6b4-9wlqz": """2024-11-18T02:40:55Z INFO  starting payments-api build=2024.11.3 commit=8f1c2ad
2024-11-18T02:41:02Z INFO  warming settlement cache entries=250000 ttl=24h
2024-11-18T02:41:29Z WARN  heap_in_use=741Mi limit=768Mi
2024-11-18T02:41:33Z ERROR liveness endpoint slow duration=6.2s threshold=5s
<container terminated: OOMKilled, exit code 137>""",
        },
    },
    "checkout": {
        "deployments": {
            "checkout-web": {
                "replicas": {"desired": 8, "ready": 8, "updated": 8, "available": 8},
                "image": "registry.internal/checkout-web:2024.11.6",
                "resources": {"requests": {"cpu": "200m", "memory": "256Mi"}, "limits": {"cpu": "500m", "memory": "512Mi"}},
                "conditions": [{"type": "Available", "status": "True", "reason": "MinimumReplicasAvailable"}],
                "rollout_history": [{"revision": 96, "image": "registry.internal/checkout-web:2024.11.6", "healthy": True}],
            }
        },
        "pods": [
            {
                "name": "checkout-web-6f4d59b7c-hh82v",
                "status": "Running",
                "ready": "1/1",
                "restarts": 0,
                "age": "2d",
                "node": "ip-10-42-6-11",
                "last_state": {},
                "cpu": "480m",
                "memory": "232Mi",
            }
        ],
        "events": [
            {
                "last_seen": "9m",
                "type": "Warning",
                "reason": "FailedGetResourceMetric",
                "object": "horizontalpodautoscaler/checkout-web",
                "message": "failed to get cpu utilization: did not receive metrics for any ready pods",
            }
        ],
        "logs": {
            "checkout-web-6f4d59b7c-hh82v": """2024-11-18T02:38:10Z INFO  request served route=/cart status=200 duration=41ms
2024-11-18T02:39:55Z WARN  cpu throttled periods=812 throttled_time=4.1s
2024-11-18T02:40:31Z WARN  upstream latency route=/v1/settlements p99=2.9s"""
        },
    },
    "platform": {
        "deployments": {
            "ingress-nginx-controller": {
                "replicas": {"desired": 3, "ready": 3, "updated": 3, "available": 3},
                "image": "registry.k8s.io/ingress-nginx/controller:v1.11.2",
                "resources": {"requests": {"cpu": "100m", "memory": "256Mi"}, "limits": {"cpu": "1", "memory": "512Mi"}},
                "conditions": [{"type": "Available", "status": "True", "reason": "MinimumReplicasAvailable"}],
                "rollout_history": [{"revision": 12, "image": "registry.k8s.io/ingress-nginx/controller:v1.11.2", "healthy": True}],
            }
        },
        "pods": [
            {
                "name": "ingress-nginx-controller-7b9c4d8f5-qq7dn",
                "status": "Running",
                "ready": "1/1",
                "restarts": 0,
                "age": "14d",
                "node": "ip-10-42-1-9",
                "last_state": {},
                "cpu": "320m",
                "memory": "288Mi",
            }
        ],
        "events": [],
        "logs": {},
    },
}


def namespace(name: str) -> dict[str, Any]:
    return CLUSTER.get(name, {"deployments": {}, "pods": [], "events": [], "logs": {}})


TERRAFORM_PLAN: dict[str, Any] = {
    "format_version": "1.2",
    "terraform_version": "1.9.5",
    "resource_changes": [
        {
            "address": "module.eks.aws_eks_node_group.workers",
            "type": "aws_eks_node_group",
            "name": "workers",
            "change": {"actions": ["update"], "before": {"scaling_config": [{"desired_size": 6}]}, "after": {"scaling_config": [{"desired_size": 9}]}},
        },
        {
            "address": "aws_security_group_rule.payments_db_ingress",
            "type": "aws_security_group_rule",
            "name": "payments_db_ingress",
            "change": {"actions": ["create"], "after": {"cidr_blocks": ["0.0.0.0/0"], "from_port": 5432, "to_port": 5432, "protocol": "tcp"}},
        },
        {
            "address": "aws_db_instance.payments",
            "type": "aws_db_instance",
            "name": "payments",
            "change": {
                "actions": ["delete", "create"],
                "before": {"instance_class": "db.r6g.large", "deletion_protection": True},
                "after": {"instance_class": "db.r6g.xlarge", "deletion_protection": False},
            },
        },
        {
            "address": "aws_s3_bucket.artifacts",
            "type": "aws_s3_bucket",
            "name": "artifacts",
            "change": {"actions": ["no-op"], "before": {}, "after": {}},
        },
        {
            "address": "kubernetes_config_map.payments_limits",
            "type": "kubernetes_config_map",
            "name": "payments_limits",
            "change": {"actions": ["update"], "before": {"data": {"memory_limit": "768Mi"}}, "after": {"data": {"memory_limit": "1280Mi"}}},
        },
    ],
}


CICD_WORKFLOWS: list[dict[str, Any]] = [
    {"id": 1011, "name": "CI", "path": ".github/workflows/ci.yml", "state": "active"},
    {"id": 1012, "name": "Deploy Staging", "path": ".github/workflows/deploy-staging.yml", "state": "active"},
    {"id": 1013, "name": "Rollback", "path": ".github/workflows/rollback.yml", "state": "active"},
    {"id": 1014, "name": "Integration Tests", "path": ".github/workflows/integration-tests.yml", "state": "active"},
]

CICD_RUNS: list[dict[str, Any]] = [
    {
        "id": 990211,
        "name": "Deploy Staging",
        "head_branch": "main",
        "head_sha": "8f1c2ad",
        "status": "completed",
        "conclusion": "success",
        "created_at": "2024-11-18T02:31:00Z",
        "duration_seconds": 412,
    },
    {
        "id": 990212,
        "name": "Integration Tests",
        "head_branch": "main",
        "head_sha": "8f1c2ad",
        "status": "completed",
        "conclusion": "failure",
        "created_at": "2024-11-18T02:39:00Z",
        "duration_seconds": 187,
        "failed_jobs": ["settlements-e2e (memory limit exceeded in test container)"],
    },
    {
        "id": 990213,
        "name": "Rollback",
        "head_branch": "main",
        "head_sha": "3c0be91",
        "status": "queued",
        "conclusion": None,
        "created_at": "2024-11-18T02:47:00Z",
        "duration_seconds": None,
    },
]
