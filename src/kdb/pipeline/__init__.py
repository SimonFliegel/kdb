"""Ingestion and dump-update pipelines."""

from kdb.pipeline.updater import ingest_file, update_source

__all__ = ["ingest_file", "update_source"]
