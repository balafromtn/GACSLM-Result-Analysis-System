"""
intelligence package — Generic Hybrid Academic Data Intelligence Engine.
"""

from .schema import AcademicSchema
from .data_store import AcademicDataStore, DataStoreRegistry, compute_dataset_version, global_data_store_registry
from .context_builder import ContextBuilder
from .engine import AcademicQueryEngine, QueryPlan, QueryResult, FilterCondition, AggregationSpec
from .memory import ConversationMemory
from .planner import QueryPlanner
from .dispatcher import HybridIntelligenceDispatcher

__all__ = [
    "AcademicSchema",
    "AcademicDataStore",
    "DataStoreRegistry",
    "compute_dataset_version",
    "global_data_store_registry",
    "ContextBuilder",
    "AcademicQueryEngine",
    "QueryPlan",
    "QueryResult",
    "FilterCondition",
    "AggregationSpec",
    "ConversationMemory",
    "QueryPlanner",
    "HybridIntelligenceDispatcher",
]
