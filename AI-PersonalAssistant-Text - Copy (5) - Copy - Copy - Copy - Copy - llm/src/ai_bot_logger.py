
# ai_bot_logger.py
"""
AI Bot Interaction Logger
Logs all chatbot interactions to the ai_bot database table for analytics and debugging.
"""

import json
import logging
import time
from datetime import datetime
from typing import Dict, Any, Optional
from sqlalchemy import text

# Import database engine from database module (same as executor.py)
try:
    from database import engine
    if engine:
        logging.info("✅ AI Bot Logger: Database engine imported successfully")
    else:
        logging.warning("⚠️ AI Bot Logger: Database engine is None")
except ImportError as e:
    engine = None
    logging.warning(f"⚠️ AI Bot Logger: Failed to import database engine: {e}")


class AIBotLogger:
    """
    Logger class for storing AI chatbot interactions in the database.
    
    Usage:
        logger = AIBotLogger()
        log_id = logger.start_log(session_id, vertical_id, user_query)
        # ... process query ...
        logger.update_log(log_id, llm_response=response, response_text=bot_reply)
        logger.complete_log(log_id, response_time_ms=1234)
    """
    
    def __init__(self):
        self.engine = engine
        self._current_log = {}
    
    def _safe_json(self, data: Any) -> Optional[str]:
        """Safely convert data to JSON string."""
        if data is None:
            return None
        try:
            return json.dumps(data, default=str, ensure_ascii=False)
        except Exception as e:
            logging.warning(f"Failed to serialize to JSON: {e}")
            return json.dumps({"error": "serialization_failed", "type": str(type(data))})
    
    def _truncate(self, text: str, max_length: int = 65000) -> str:
        """Truncate text to fit in database column."""
        if text and len(text) > max_length:
            return text[:max_length] + "... [TRUNCATED]"
        return text
    
    def log_interaction(
        self,
        # Required fields
        session_id: str,
        user_query: str,
        query_type: str,
        
        # Optional session info
        vertical_id: int = None,
        vertical_name: str = None,
        username: str = None,
        
        # LLM details
        llm_request: Dict = None,
        llm_response: Dict = None,
        llm_model: str = None,
        
        # Extracted parameters
        device_id: int = None,
        device_name: str = None,
        parameter_name: str = None,
        time_start: str = None,
        time_end: str = None,
        
        # Database query
        sql_query: str = None,
        sql_tables: str = None,
        sql_rows_returned: int = None,
        
        # Response details
        response_text: str = None,
        response_data: Dict = None,
        response_status: str = "success",
        error_message: str = None,
        
        # File details
        file_generated: bool = False,
        file_name: str = None,
        file_size: str = None,
        file_rows: int = None,
        
        # Performance
        response_time_ms: int = None,
        llm_time_ms: int = None,
        db_time_ms: int = None
    ) -> Optional[int]:
        """
        Log a complete interaction to the database.
        
        Returns:
            int: The ID of the inserted log record, or None if failed
        """
        if not self.engine:
            logging.debug("Database engine not available, skipping AI bot log")
            return None
        
        # Parse time strings to datetime
        time_start_dt = None
        time_end_dt = None
        
        if time_start:
            try:
                time_start_clean = time_start.split('.')[0].replace('Z', '').replace('T', ' ')
                time_start_dt = datetime.fromisoformat(time_start_clean)
            except:
                pass
        
        if time_end:
            try:
                time_end_clean = time_end.split('.')[0].replace('Z', '').replace('T', ' ')
                time_end_dt = datetime.fromisoformat(time_end_clean)
            except:
                pass
        
        sql = """
        INSERT INTO ai_bot (
            session_id, vertical_id, vertical_name, username,
            user_query, query_type,
            llm_request, llm_response, llm_model,
            device_id, device_name, parameter_name, time_start, time_end,
            sql_query, sql_tables, sql_rows_returned,
            response_text, response_data, response_status, error_message,
            file_generated, file_name, file_size, file_rows,
            response_time_ms, llm_time_ms, db_time_ms
        ) VALUES (
            :session_id, :vertical_id, :vertical_name, :username,
            :user_query, :query_type,
            :llm_request, :llm_response, :llm_model,
            :device_id, :device_name, :parameter_name, :time_start, :time_end,
            :sql_query, :sql_tables, :sql_rows_returned,
            :response_text, :response_data, :response_status, :error_message,
            :file_generated, :file_name, :file_size, :file_rows,
            :response_time_ms, :llm_time_ms, :db_time_ms
        )
        """
        
        params = {
            "session_id": session_id[:100] if session_id else None,
            "vertical_id": vertical_id,
            "vertical_name": vertical_name[:255] if vertical_name else None,
            "username": username[:100] if username else None,
            "user_query": self._truncate(user_query),
            "query_type": query_type[:50] if query_type else "unknown",
            "llm_request": self._safe_json(llm_request),
            "llm_response": self._safe_json(llm_response),
            "llm_model": llm_model[:100] if llm_model else None,
            "device_id": device_id,
            "device_name": device_name[:255] if device_name else None,
            "parameter_name": parameter_name[:255] if parameter_name else None,
            "time_start": time_start_dt,
            "time_end": time_end_dt,
            "sql_query": self._truncate(sql_query),
            "sql_tables": sql_tables[:500] if sql_tables else None,
            "sql_rows_returned": sql_rows_returned,
            "response_text": self._truncate(response_text),
            "response_data": self._safe_json(response_data),
            "response_status": response_status[:20] if response_status else "success",
            "error_message": self._truncate(error_message, 5000),
            "file_generated": file_generated,
            "file_name": file_name[:255] if file_name else None,
            "file_size": file_size[:50] if file_size else None,
            "file_rows": file_rows,
            "response_time_ms": response_time_ms,
            "llm_time_ms": llm_time_ms,
            "db_time_ms": db_time_ms
        }
        
        try:
            with self.engine.connect() as conn:
                result = conn.execute(text(sql), params)
                conn.commit()
                log_id = result.lastrowid
                logging.info(f"✅ AI Bot log saved: ID={log_id}, type={params.get('query_type')}")
                return log_id
        except Exception as e:
            logging.error(f"❌ Failed to save AI Bot log: {e}")
            import traceback
            traceback.print_exc()
            return None


# Global logger instance
_ai_bot_logger = None


def get_ai_bot_logger() -> AIBotLogger:
    """Get the singleton AI Bot logger instance."""
    global _ai_bot_logger
    if _ai_bot_logger is None:
        _ai_bot_logger = AIBotLogger()
    return _ai_bot_logger


def log_chat_interaction(
    session_id: str,
    vertical_id: int,
    user_message: str,
    llm_result: Dict,
    response: str,
    response_time: float,
    response_data: Dict = None,
    error: str = None,
    vertical_name: str = None,
    username: str = None,
    llm_time: float = None,
    db_time: float = None,
    sql_query: str = None,
    sql_tables: str = None,
    sql_rows: int = None
) -> Optional[int]:
    """
    Convenience function to log a chat interaction.
    
    Args:
        session_id: Session identifier
        vertical_id: Vertical/organization ID
        user_message: Original user query
        llm_result: Full LLM response dictionary
        response: Bot response text
        response_time: Total response time in seconds
        response_data: Additional response data (optional)
        error: Error message if failed (optional)
        vertical_name: Vertical name (optional)
        username: Username (optional)
        llm_time: LLM processing time in seconds (optional)
        db_time: Database query time in seconds (optional)
        sql_query: SQL query executed (optional)
        sql_tables: Tables queried (optional)
        sql_rows: Rows returned (optional)
    
    Returns:
        int: Log ID or None if failed
    """
    logger = get_ai_bot_logger()
    
    # Extract fields from LLM result
    query_type = llm_result.get('action', 'unknown') if llm_result else 'unknown'
    device_id = llm_result.get('device_id') if llm_result else None
    device_name = llm_result.get('device_name') if llm_result else None
    parameter_name = llm_result.get('parameter') if llm_result else None
    time_start = llm_result.get('time_start') if llm_result else None
    time_end = llm_result.get('time_end') if llm_result else None
    
    # Check if file was generated (for reports)
    file_generated = False
    file_name = None
    file_size = None
    file_rows = None
    
    if response_data:
        if response_data.get('download_ready'):
            file_generated = True
            file_name = response_data.get('file_name')
            file_size = response_data.get('file_size')
            file_rows = response_data.get('rows')
    
    # Determine response status
    response_status = "error" if error else "success"
    if llm_result and (llm_result.get('needs_device') or llm_result.get('needs_parameter')):
        response_status = "partial"
    
    return logger.log_interaction(
        session_id=session_id,
        vertical_id=vertical_id,
        vertical_name=vertical_name,
        username=username,
        user_query=user_message,
        query_type=query_type,
        llm_response=llm_result,
        llm_model="gpt-4o-mini",  # Update if using different model
        device_id=device_id,
        device_name=device_name,
        parameter_name=parameter_name,
        time_start=time_start,
        time_end=time_end,
        sql_query=sql_query,
        sql_tables=sql_tables,
        sql_rows_returned=sql_rows,
        response_text=response,
        response_data=response_data,
        response_status=response_status,
        error_message=error,
        file_generated=file_generated,
        file_name=file_name,
        file_size=file_size,
        file_rows=file_rows,
        response_time_ms=int(response_time * 1000) if response_time else None,
        llm_time_ms=int(llm_time * 1000) if llm_time else None,
        db_time_ms=int(db_time * 1000) if db_time else None
    )


# ==================== ANALYTICS FUNCTIONS ====================

def get_daily_stats(days: int = 30) -> list:
    """Get daily usage statistics for the last N days."""
    if not engine:
        return []
    
    sql = """
    SELECT 
        DATE(created_at) as date,
        COUNT(*) as total_queries,
        COUNT(DISTINCT session_id) as unique_sessions,
        AVG(response_time_ms) as avg_response_time_ms,
        SUM(CASE WHEN response_status = 'success' THEN 1 ELSE 0 END) as successful,
        SUM(CASE WHEN response_status = 'error' THEN 1 ELSE 0 END) as errors
    FROM ai_bot
    WHERE created_at >= DATE_SUB(NOW(), INTERVAL :days DAY)
    GROUP BY DATE(created_at)
    ORDER BY date DESC
    """
    
    try:
        with engine.connect() as conn:
            result = conn.execute(text(sql), {"days": days}).fetchall()
            return [dict(row._mapping) for row in result]
    except Exception as e:
        logging.error(f"Failed to get daily stats: {e}")
        return []


def get_query_type_stats(days: int = 30) -> list:
    """Get statistics by query type."""
    if not engine:
        return []
    
    sql = """
    SELECT 
        query_type,
        COUNT(*) as count,
        AVG(response_time_ms) as avg_response_time_ms,
        SUM(CASE WHEN response_status = 'success' THEN 1 ELSE 0 END) as successful,
        SUM(CASE WHEN response_status = 'error' THEN 1 ELSE 0 END) as errors
    FROM ai_bot
    WHERE created_at >= DATE_SUB(NOW(), INTERVAL :days DAY)
    GROUP BY query_type
    ORDER BY count DESC
    """
    
    try:
        with engine.connect() as conn:
            result = conn.execute(text(sql), {"days": days}).fetchall()
            return [dict(row._mapping) for row in result]
    except Exception as e:
        logging.error(f"Failed to get query type stats: {e}")
        return []


def get_session_history(session_id: str, limit: int = 50) -> list:
    """Get chat history for a specific session."""
    if not engine:
        return []
    
    sql = """
    SELECT 
        id, user_query, query_type, device_name, parameter_name,
        response_text, response_status, response_time_ms, created_at
    FROM ai_bot
    WHERE session_id = :session_id
    ORDER BY created_at DESC
    LIMIT :limit
    """
    
    try:
        with engine.connect() as conn:
            result = conn.execute(text(sql), {"session_id": session_id, "limit": limit}).fetchall()
            return [dict(row._mapping) for row in result]
    except Exception as e:
        logging.error(f"Failed to get session history: {e}")
        return []


def get_error_logs(days: int = 7, limit: int = 100) -> list:
    """Get recent error logs for debugging."""
    if not engine:
        return []
    
    sql = """
    SELECT 
        id, session_id, vertical_name, user_query, query_type,
        error_message, response_time_ms, created_at
    FROM ai_bot
    WHERE response_status = 'error'
        AND created_at >= DATE_SUB(NOW(), INTERVAL :days DAY)
    ORDER BY created_at DESC
    LIMIT :limit
    """
    
    try:
        with engine.connect() as conn:
            result = conn.execute(text(sql), {"days": days, "limit": limit}).fetchall()
            return [dict(row._mapping) for row in result]
    except Exception as e:
        logging.error(f"Failed to get error logs: {e}")
        return []