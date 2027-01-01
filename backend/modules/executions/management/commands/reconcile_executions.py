import json

from django.core.management.base import BaseCommand

from modules.executions.application.reconciler import reconcile_stale_executions


class Command(BaseCommand):
    help = "Re-dispatch stale queued executions (or fail them after max attempts)."

    def add_arguments(self, parser):
        parser.add_argument("--ttl-seconds", type=int, default=None)
        parser.add_argument("--max-attempts", type=int, default=None)
        parser.add_argument("--loop", action="store_true", help="Run continuously.")
        parser.add_argument("--interval", type=int, default=60, help="Loop interval seconds.")

    def handle(self, *args, **options):
        ttl = options["ttl_seconds"]
        max_attempts = options["max_attempts"]
        if options["loop"]:
            import time

            self.stdout.write("Starting execution reconciler loop...")
            while True:
                stats = reconcile_stale_executions(ttl_seconds=ttl, max_attempts=max_attempts)
                self.stdout.write(json.dumps(stats, sort_keys=True))
                time.sleep(max(1, options["interval"]))
        stats = reconcile_stale_executions(ttl_seconds=ttl, max_attempts=max_attempts)
        self.stdout.write(json.dumps(stats, sort_keys=True))
