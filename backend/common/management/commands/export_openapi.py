"""Export QuantNest's deterministic OpenAPI 3.1 schema for CI contract checks."""
import json
from pathlib import Path

from django.core.management.base import BaseCommand

from common.openapi import build_openapi_schema


class Command(BaseCommand):
    help = "Export QuantNest OpenAPI 3.1 JSON schema to stdout or a file."

    def add_arguments(self, parser):
        parser.add_argument("--output", type=str, default="", help="Optional output file path.")

    def handle(self, *args, **options):
        schema = build_openapi_schema()
        serialized = json.dumps(schema, indent=2, sort_keys=True) + "\n"
        output = options["output"]
        if output:
            target = Path(output)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(serialized, encoding="utf-8")
            self.stdout.write(
                self.style.SUCCESS(
                    f"Exported OpenAPI {schema['openapi']} schema ({len(schema['paths'])} paths, "
                    f"{len(schema['components']['schemas'])} schemas) to {target}"
                )
            )
        else:
            self.stdout.write(serialized)
