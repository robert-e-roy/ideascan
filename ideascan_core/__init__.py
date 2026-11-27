"""ideascan engine. One module per job (the split should map onto files in a Swift port):

  config    load config.toml
  textutil  tokenizing and phrase matching
  llm       model backends (ollama, openai-compatible, anthropic, command) and the fallback chain
  card      idea text -> structured card (model proposes, the text is ground truth)
  appstore  public iTunes Search API client (spaced, cached) and the scan
  rubric    gates, the eight rows, the decision
  scout     prepare (model + network) and finalize (your input + decision)
  report    text, JSON, TSV for the Ideas sheet, ledger line
"""
from .appstore import Client, ScanError, run_scan
from .card import build_card
from .config import ConfigError, load_config, max_score
from .rubric import decide
from .scout import finalize, prepare

__all__ = ["Client", "ScanError", "run_scan", "build_card", "ConfigError", "load_config",
           "max_score", "decide", "finalize", "prepare"]
