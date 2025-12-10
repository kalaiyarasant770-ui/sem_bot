
# main.py
"""
SIMPLIFIED MAIN - Routes and Orchestration Only.
No keywords, no if-else classification, no regex for intent detection.
All understanding is done by LLM Brain.
"""

import logging
import time
import base64
import json
import re
from pathlib import Path
from datetime import datetime, timedelta
from flask import Flask, request, jsonify, Response
from flask_cors import CORS
from openai import OpenAI
from sqlalchemy import text
import pandas as pd
from threading import Lock
from typing import Dict, List, Optional

# === CONFIG ===
from config import OPENAI_API_KEY, OPENAI_MODEL, TARIFF_RATE

# === DATABASE ===
from database import engine

# === MEMORY ===
from memory import (
    redis_client, generate_session_id, get_conversation_history,
    add_message_to_history, clear_conversation_history, save_conversation_history
)

# === AUTH ===
from auth import authenticate_user

# === RAG ===
from rag_system import RAGSystem, auto_load_documents

# === NEW MODULES ===
from llm_brain import understand_query, get_default_time_range
from executor import (
    execute_parameter_query,
    execute_metrics_query,
    execute_report_query,
    execute_advisory_query,
    get_device_list_response,
    get_parameter_list_response,
    format_parameter_response,
    format_metrics_response
)

# === UTILS (for Excel) ===
from utils import generate_excel_report_in_memory

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s | %(levelname)s | %(message)s',
    handlers=[logging.StreamHandler()]
)
logging.getLogger().setLevel(logging.INFO)

# === GLOBAL CACHE ===
VERTICAL_DEVICE_CACHE: Dict[int, pd.DataFrame] = {}
VERTICAL_PARAM_CACHE: Dict[int, pd.DataFrame] = {}
PARAM_CACHE: Dict[int, pd.DataFrame] = {}
CACHE_LOCK = Lock()

SCRIPT_DIR = Path(__file__).parent.resolve()

# === DEVICE TYPE MAPPING (INT → NAME) ===
DEVICE_TYPE_MAP = {
    0: "Outcomer",
    1: "Chiller",
    2: "Water",
    3: "Temperature",
    4: "Main Incomer",
    5: "DG",
    6: "Others"
}

# ==================== MODULE INITIALIZATION ====================
app_start_time = time.time()
logging.info("="*80)
logging.info("IOT MONITORING CHATBOT - STARTING (NEW ARCHITECTURE)")
logging.info("="*80)

# Flask
app = Flask(__name__)
app.secret_key = 'your-secret-key-here-change-this-in-production'
CORS(app)

# RAG System
rag_system = RAGSystem()
auto_load_documents(rag_system)

# OpenAI
openai_client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None
if openai_client:
    logging.info("✅ OpenAI client ready")
else:
    logging.warning("⚠️ OpenAI API key missing")

logging.info("="*80)
logging.info(f"APPLICATION READY! ({time.time() - app_start_time:.2f}s)")
logging.info("="*80)

# ==================== DEVICE/PARAMETER LOADING ====================

def load_devices_for_vertical(vertical_id: int) -> pd.DataFrame:
    """Load devices for a vertical from database."""
    with CACHE_LOCK:
        if vertical_id in VERTICAL_DEVICE_CACHE:
            logging.info(f"CACHE HIT: vertical_id={vertical_id}")
            return VERTICAL_DEVICE_CACHE[vertical_id]
    
    logging.info(f"\n{'='*80}")
    logging.info(f"🔍 LOADING DEVICES FOR VERTICAL_ID={vertical_id}")
    logging.info(f"{'='*80}")
    
    sql = """
    SELECT 
        c.cluster_id, c.cluster_name, c.vertical_id,
        v.vertical_name,
        d.device_id, d.device_name, d.device_type, d.slave_id
    FROM devices d
    JOIN cluster c ON d.cluster_id = c.cluster_id
    LEFT JOIN vertical v ON c.vertical_id = v.vertical_id
    WHERE c.vertical_id = :vertical_id AND c.isdelete = 0 AND d.isdelete = 0
    ORDER BY c.cluster_name, d.device_name
    """
    try:
        with engine.connect() as conn:
            df = pd.read_sql(text(sql), conn, params={"vertical_id": vertical_id})
        
        if df.empty:
            logging.warning(f"⚠️ No devices found for vertical {vertical_id}")
            return pd.DataFrame()
        
        # Map device_type integer to name using DEVICE_TYPE_MAP
        df['device_type_name'] = df['device_type'].map(DEVICE_TYPE_MAP).fillna("Unknown")
        # Fill missing vertical_name
        df['vertical_name'] = df['vertical_name'].fillna('Unknown')
        df = df[['cluster_name', 'cluster_id', 'vertical_id', 'vertical_name', 'device_name', 'device_type_name', 'device_type', 'device_id', 'slave_id']]
        
        logging.info(f"✅ LOADED {len(df)} DEVICES:")
        logging.info("\n" + df[['cluster_name', 'cluster_id', 'device_name', 'device_type_name', 'device_type', 'device_id']].to_string(index=False))
        logging.info(f"{'='*80}\n")
        
        with CACHE_LOCK:
            VERTICAL_DEVICE_CACHE[vertical_id] = df
        
        return df
        
    except Exception as e:
        logging.error(f"❌ Failed to load devices: {e}")
        return pd.DataFrame()


def load_parameters_for_vertical(vertical_id: int, df_devices: pd.DataFrame) -> pd.DataFrame:
    """Load parameters for all devices in a vertical."""
    with CACHE_LOCK:
        if vertical_id in VERTICAL_PARAM_CACHE:
            return VERTICAL_PARAM_CACHE[vertical_id]
    
    logging.info(f"📦 Loading parameters for vertical_id={vertical_id}")
    
    if df_devices.empty:
        return pd.DataFrame(columns=["device_id", "device_name", "pin", "parameter"])
    
    try:
        # Get cluster IDs
        with engine.connect() as conn:
            cluster_rows = conn.execute(
                text("SELECT cluster_id FROM cluster WHERE vertical_Id=:vid AND isdelete=0"),
                {"vid": vertical_id}
            ).fetchall()
        
        cluster_ids = [row[0] for row in cluster_rows]
        if not cluster_ids:
            return pd.DataFrame(columns=["device_id", "device_name", "pin", "parameter"])
        
        # Get datastream entries
        with engine.connect() as conn:
            ds_rows = conn.execute(
                text("""
                    SELECT cluster_Id, address
                    FROM datastream
                    WHERE cluster_Id IN :cl_ids AND isdelete = 0
                """),
                {"cl_ids": tuple(cluster_ids)}
            ).fetchall()
        
        device_lookup = df_devices.set_index("device_id")["device_name"].to_dict()
        all_rows = []
        
        for cluster_id, address_json in ds_rows:
            if not address_json:
                continue
            try:
                address_blocks = json.loads(address_json)
            except:
                continue
            if not isinstance(address_blocks, list):
                continue
            
            for block in address_blocks:
                if not isinstance(block, dict):
                    continue
                pin = block.get("pin")
                if not pin:
                    continue
                
                for key, val in block.items():
                    if not key.startswith("address-"):
                        continue
                    if not isinstance(val, dict):
                        continue
                    
                    params_name = val.get("params")
                    devices_list = val.get("devices", [])
                    
                    if not params_name or not isinstance(devices_list, list):
                        continue
                    
                    for dev_id in devices_list:
                        try:
                            dev_id_int = int(dev_id)
                        except:
                            continue
                        if dev_id_int in device_lookup:
                            all_rows.append({
                                "device_id": dev_id_int,
                                "device_name": device_lookup[dev_id_int],
                                "pin": pin,
                                "parameter": params_name.strip()
                            })
        
        if all_rows:
            df = pd.DataFrame(all_rows).drop_duplicates(
                subset=['device_id', 'pin', 'parameter'], keep='first'
            ).reset_index(drop=True)
        else:
            df = pd.DataFrame(columns=["device_id", "device_name", "pin", "parameter"])
        
        with CACHE_LOCK:
            VERTICAL_PARAM_CACHE[vertical_id] = df
        
        logging.info(f"✅ Loaded {len(df)} parameter mappings")
        return df
        
    except Exception as e:
        logging.error(f"❌ Failed to load parameters: {e}")
        return pd.DataFrame(columns=["device_id", "device_name", "pin", "parameter"])


# ==================== MAIN CHAT ROUTE ====================

# Import AI Bot Logger for interaction tracking
try:
    from ai_bot_logger import log_chat_interaction
    AI_BOT_LOGGING_ENABLED = True
    logging.info("✅ AI Bot Logger enabled")
except ImportError:
    AI_BOT_LOGGING_ENABLED = False
    log_chat_interaction = None
    logging.warning("⚠️ AI Bot Logger not available - interactions will not be logged to database")


@app.route('/chat', methods=['POST'])
def chat():
    """Main chat endpoint - SIMPLIFIED."""
    start_time = time.time()
    data = request.get_json()
    user_message = data.get('message', '').strip()
    session_id = data.get('session_id')
    vertical_id = data.get('vertical_id')

    logging.info(f"\n{'='*80}")
    logging.info(f"💬 NEW CHAT REQUEST")
    logging.info(f"{'='*80}")
    logging.info(f"Message: {user_message}")
    logging.info(f"Session: {session_id[:8] if session_id else 'None'}...")
    logging.info(f"Vertical: {vertical_id}")

    if not user_message:
        return jsonify({"response": "Please enter a message."}), 400
    
    if not vertical_id:
        logging.error("❌ No vertical_id in request")
        return jsonify({"response": "Session expired. Please login again."}), 401

    df_devices = load_devices_for_vertical(vertical_id)
    if df_devices.empty:
        logging.error(f"❌ No devices for vertical_id={vertical_id}")
        return jsonify({"response": "No devices found in this vertical."}), 400
    
    df_params = load_parameters_for_vertical(vertical_id, df_devices)
    device_list = df_devices.to_dict('records')
    param_list = df_params.to_dict('records') if not df_params.empty else []
    
    logging.info(f"📦 Loaded {len(device_list)} devices, {len(param_list)} parameters")

    if not session_id:
        session_id = generate_session_id()
    
    conversation_history = get_conversation_history(session_id)
    logging.info(f"📜 Loaded {len(conversation_history)} history messages")

    quick_response = handle_quick_system_query(user_message, device_list, df_devices)
    if quick_response:
        quick_response_time = time.time() - start_time
        logging.info(f"Quick response for system query")
        add_message_to_history(session_id, "user", user_message)
        add_message_to_history(session_id, "assistant", quick_response)
        
        # ✅ Log quick query to ai_bot table
        if AI_BOT_LOGGING_ENABLED and log_chat_interaction:
            try:
                # Determine query type from message
                query_lower = user_message.lower()
                if 'cluster' in query_lower:
                    quick_query_type = 'list_clusters'
                elif 'device' in query_lower:
                    quick_query_type = 'list_devices'
                elif 'vertical' in query_lower:
                    quick_query_type = 'list_verticals'
                else:
                    quick_query_type = 'quick_system_query'
                
                logging.info(f"📝 Logging quick query to ai_bot table...")
                log_id = log_chat_interaction(
                    session_id=session_id,
                    vertical_id=vertical_id,
                    user_message=user_message,
                    llm_result={'action': quick_query_type},
                    response=quick_response,
                    response_time=quick_response_time,
                    response_data=None,
                    error=None
                )
                if log_id:
                    logging.info(f"✅ Quick query logged with ID: {log_id}")
            except Exception as log_error:
                logging.error(f"❌ Failed to log quick query: {log_error}")
                import traceback
                traceback.print_exc()
        
        return jsonify({
            "response": quick_response,
            "session_id": session_id,
            "response_time": quick_response_time
        })

    llm_result = understand_query(
        user_message=user_message,
        devices=device_list,
        parameters=param_list,
        conversation_history=conversation_history
    )
    
    action = llm_result.get('action', 'general')
    logging.info(f"🎯 LLM Action: {action}")
    
    # ==================== LLM RESULT VALIDATION & CORRECTION ====================
    # Fix common LLM mistakes
    
    # 1. Fix device_id / device_name mismatch
    llm_device_name = llm_result.get('device_name')
    llm_device_id = llm_result.get('device_id')
    
    if llm_device_name and llm_device_id:
        # Find the actual device by ID
        device_by_id = df_devices[df_devices['device_id'] == llm_device_id]
        if not device_by_id.empty:
            actual_name = device_by_id.iloc[0]['device_name']
            if actual_name != llm_device_name:
                logging.warning(f"⚠️ Device mismatch: LLM said '{llm_device_name}' (ID: {llm_device_id}) but ID {llm_device_id} is '{actual_name}'")
                # Try to find device by name instead
                device_by_name = df_devices[df_devices['device_name'].str.lower() == llm_device_name.lower()]
                if not device_by_name.empty:
                    correct_id = int(device_by_name.iloc[0]['device_id'])
                    logging.info(f"✅ Correcting device_id from {llm_device_id} to {correct_id} (based on name '{llm_device_name}')")
                    llm_result['device_id'] = correct_id
    
    # 2. Fix missing time for parameter-only follow-ups - get from conversation history
    if action == 'parameter_query' and llm_result.get('parameter'):
        llm_time_start = llm_result.get('time_start', '')
        llm_time_end = llm_result.get('time_end', '')
        
        # Check if time looks like "today" (LLM defaulted to current date instead of using history)
        current_date_str = datetime.now().strftime('%Y-%m-%d')
        time_is_today = current_date_str in str(llm_time_start)
        
        # Check if query is parameter-only (no time mentioned by user)
        query_lower = user_message.lower()
        time_keywords = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec',
                        'yesterday', 'today', 'last', 'past', 'week', 'month', 'day', 'hour',
                        '2024', '2025', '-', '/', 'am', 'pm']
        user_mentioned_time = any(kw in query_lower for kw in time_keywords)
        
        if time_is_today and not user_mentioned_time and conversation_history:
            logging.info(f"🔍 Parameter-only follow-up detected - searching history for time...")
            # Search conversation history for the last time range used
            for msg in reversed(conversation_history):
                if msg.get('role') == 'assistant':
                    content = msg.get('content', '')
                    # Look for time patterns in previous responses
                    import re
                    # Pattern: "from YYYY-MM-DD HH:MM:SS to YYYY-MM-DD HH:MM:SS"
                    time_pattern = r'from (\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}) to (\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})'
                    match = re.search(time_pattern, content)
                    if match:
                        history_start = match.group(1).replace(' ', 'T')
                        history_end = match.group(2).replace(' ', 'T')
                        logging.info(f"✅ Found time in history: {history_start} to {history_end}")
                        llm_result['time_start'] = history_start
                        llm_result['time_end'] = history_end
                        break
                    
                    # Alternative pattern: "Data from YYYY-MM-DD HH:MM:SS to YYYY-MM-DD HH:MM:SS"
                    time_pattern2 = r'Data from (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) to (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})'
                    match2 = re.search(time_pattern2, content)
                    if match2:
                        history_start = match2.group(1).replace(' ', 'T')
                        history_end = match2.group(2).replace(' ', 'T')
                        logging.info(f"✅ Found time in history: {history_start} to {history_end}")
                        llm_result['time_start'] = history_start
                        llm_result['time_end'] = history_end
                        break
    
    # ==================== END LLM RESULT VALIDATION ====================
    
    # ==================== COUNT QUERY OVERRIDE ====================
    # If user asked "how many" but LLM returned list_parameters or list_devices,
    # override to return just the count
    query_lower = user_message.lower()
    is_count_query = any(phrase in query_lower for phrase in ['how many', 'count', 'total'])
    
    if is_count_query and action in ['list_parameters', 'list_devices']:
        logging.info(f"🔄 Count query detected - overriding {action} to return count only")
        
        if action == 'list_parameters':
            device_id = llm_result.get('device_id')
            device_name = llm_result.get('device_name', 'Unknown')
            
            if device_id:
                # Find cluster_id for this device
                device_row = df_devices[df_devices['device_id'] == device_id]
                if not device_row.empty:
                    cluster_id = int(device_row.iloc[0]['cluster_id'])
                    device_name = device_row.iloc[0]['device_name']
                    
                    # Get parameter count
                    from executor import get_available_parameters
                    params = get_available_parameters(cluster_id, device_id)
                    params = list(set(params)) if params else []
                    
                    response = f"{device_name} has {len(params)} parameters available."
                    response_data = {}
                    
                    # Skip normal action processing
                    add_message_to_history(session_id, 'user', user_message)
                    add_message_to_history(session_id, 'assistant', response)
                    
                    response_time = time.time() - start_time
                    logging.info(f"\n✅ RESPONSE ({response_time:.2f}s):")
                    logging.info(f"{response[:200]}...")
                    logging.info(f"{'='*80}\n")
                    
                    # Log to ai_bot table
                    if AI_BOT_LOGGING_ENABLED and log_chat_interaction:
                        try:
                            log_chat_interaction(
                                session_id=session_id,
                                vertical_id=vertical_id,
                                user_message=user_message,
                                llm_result={'action': 'count_parameters', 'device_name': device_name},
                                response=response,
                                response_time=response_time,
                                response_data=None,
                                error=None
                            )
                        except Exception as log_error:
                            logging.warning(f"⚠️ Failed to log: {log_error}")
                    
                    return jsonify({
                        "response": response,
                        "session_id": session_id,
                        "response_time": response_time
                    })
        
        elif action == 'list_devices':
            response = f"There are {len(device_list)} devices available."
            
            add_message_to_history(session_id, 'user', user_message)
            add_message_to_history(session_id, 'assistant', response)
            
            response_time = time.time() - start_time
            logging.info(f"\n✅ RESPONSE ({response_time:.2f}s): {response}")
            
            if AI_BOT_LOGGING_ENABLED and log_chat_interaction:
                try:
                    log_chat_interaction(
                        session_id=session_id,
                        vertical_id=vertical_id,
                        user_message=user_message,
                        llm_result={'action': 'count_devices'},
                        response=response,
                        response_time=response_time,
                        response_data=None,
                        error=None
                    )
                except Exception as log_error:
                    logging.warning(f"⚠️ Failed to log: {log_error}")
            
            return jsonify({
                "response": response,
                "session_id": session_id,
                "response_time": response_time
            })
    # ==================== END COUNT QUERY OVERRIDE ====================

    response = ""
    response_data = {}
    error_message = None  # Track errors for logging
    
    try:
        if action == 'parameter_query':
            response, response_data = handle_parameter_action(llm_result, device_list, df_devices, user_message)
        elif action == 'metrics':
            response, response_data = handle_metrics_action(llm_result, device_list, df_devices, user_message)
        elif action == 'status':
            response, response_data = handle_status_action(llm_result, device_list, df_devices, user_message)
        elif action == 'dashboard':
            response, response_data = handle_dashboard_action(llm_result, device_list, df_devices, redis_client)
        elif action == 'report':
            response, response_data = handle_report_action(llm_result, device_list, df_devices, user_message)
        elif action == 'advisory':
            response, response_data = handle_advisory_action(llm_result)
        elif action == 'list_devices':
            response = get_device_list_response(device_list)
        elif action == 'list_parameters':
            response, response_data = handle_list_parameters_action(llm_result, device_list, df_devices)
        elif action == 'greeting':
            response = llm_result.get('message', 'Hello! How can I help you with your devices today?')
        elif action == 'general':
            response = llm_result.get('message', "I'm here to help with device monitoring.")
        elif action == 'error':
            response = llm_result.get('message', 'Something went wrong. Please try again.')
            error_message = llm_result.get('message', 'Unknown error')
        else:
            if llm_result.get('needs_device') or llm_result.get('needs_parameter'):
                response = llm_result.get('message', 'Could you please provide more details?')
            else:
                response = llm_result.get('message', 'I understood your request but encountered an issue.')
    
    except Exception as e:
        logging.error(f"❌ Action execution failed: {e}")
        import traceback
        traceback.print_exc()
        response = f"Sorry, I encountered an error processing your request. Please try again."
        error_message = str(e)

    add_message_to_history(session_id, 'user', user_message)
    add_message_to_history(session_id, 'assistant', response)

    response_time = time.time() - start_time
    
    logging.info(f"\n✅ RESPONSE ({response_time:.2f}s):")
    logging.info(f"{response[:200]}...")
    logging.info(f"{'='*80}\n")

    response_payload = {
        "response": response,
        "session_id": session_id,
        "response_time": response_time
    }
    
    if response_data.get('download_ready'):
        response_payload['download_ready'] = True
        response_payload['report_id'] = response_data['report_id']
        response_payload['download_filename'] = response_data['download_filename']
        response_payload['rows'] = response_data['rows']
        response_payload['file_size'] = response_data['file_size']
    
    # Add chart data for dashboard responses (PNG only)
    if response_data.get('type') == 'dashboard' and response_data.get('has_chart'):
        response_payload['has_chart'] = True
        response_payload['chart_id'] = response_data.get('chart_id')
        response_payload['chart_base64'] = response_data.get('chart_base64')
        response_payload['total_power_kwh'] = response_data.get('total_power_kwh', 0)
        response_payload['total_cost'] = response_data.get('total_cost', 0)

    # ✅ Log interaction to ai_bot table
    if AI_BOT_LOGGING_ENABLED and log_chat_interaction:
        try:
            logging.info(f"📝 Logging interaction to ai_bot table...")
            log_id = log_chat_interaction(
                session_id=session_id,
                vertical_id=vertical_id,
                user_message=user_message,
                llm_result=llm_result,
                response=response,
                response_time=response_time,
                response_data=response_data if response_data else None,
                error=error_message
            )
            if log_id:
                logging.info(f"✅ Interaction logged with ID: {log_id}")
            else:
                logging.warning(f"⚠️ Interaction logging returned None")
        except Exception as log_error:
            logging.error(f"❌ Failed to log interaction: {log_error}")
            import traceback
            traceback.print_exc()
    else:
        logging.debug(f"📝 AI Bot logging disabled or not available")

    return jsonify(response_payload)


# ==================== QUICK SYSTEM QUERY HANDLER ====================

def handle_quick_system_query(user_message: str, device_list: List, df_devices: pd.DataFrame) -> Optional[str]:
    """Handle common system info queries directly without LLM - only for simple list queries."""
    query = user_message.lower().strip()
    
    # Build cluster and vertical info first
    clusters = {}
    for d in device_list:
        cid = d.get('cluster_id')
        cname = d.get('cluster_name', 'Unknown')
        if cid and cid not in clusters:
            clusters[cid] = cname
    
    verticals = {}
    for d in device_list:
        vid = d.get('vertical_id')
        vname = d.get('vertical_name', 'Unknown')
        if vid and vid not in verticals:
            verticals[vid] = vname
    
    # Let LLM handle queries that need context or involve:
    # - Count queries (how many, count, total)
    # - Parameter queries (avail param, etc.)
    # - Any query with device ID or specific device name
    llm_patterns = [
        'avail param', 'available param', 'parameter list', 'show param', 'list param',
        'how many', 'count', 'total'
    ]
    if any(p in query for p in llm_patterns):
        return None  # Let LLM handle
    
    # Check if query mentions a specific device ID or device name
    for d in device_list:
        device_name = d.get('device_name', '').lower()
        device_id = str(d.get('device_id', ''))
        if device_name in query or device_id in query:
            return None  # Let LLM handle device-specific queries
    
    # ==================== CLUSTER DEVICE QUERIES ====================
    cluster_device_query = False
    target_cluster_id = None
    target_cluster_name = None
    
    for cid, cname in clusters.items():
        cname_lower = cname.lower()
        if cname_lower in query or str(cid) in query:
            if any(word in query for word in ['device', 'what', 'list', 'show', 'present']):
                cluster_device_query = True
                target_cluster_id = cid
                target_cluster_name = cname
                break
    
    if cluster_device_query and target_cluster_id:
        devices_in_cluster = [d for d in device_list if d.get('cluster_id') == target_cluster_id]
        if not devices_in_cluster:
            return f"No devices found in {target_cluster_name}."
        lines = [f"Devices in {target_cluster_name} ({len(devices_in_cluster)}):"]
        for i, d in enumerate(devices_in_cluster, 1):
            dname = d.get('device_name', 'Unknown')
            did = d.get('device_id', '')
            lines.append(f"{i}. {dname} (id: {did})")
        return "\n".join(lines)
    
    cluster_patterns = ['cluster', 'clusters', 'cluster list', 'cluster detail', 'cluster details']
    if any(p in query for p in cluster_patterns) and len(query) < 30:
        if not clusters:
            return "No clusters available."
        lines = [f"Available clusters ({len(clusters)}):"]
        for i, (cid, cname) in enumerate(clusters.items(), 1):
            lines.append(f"{i}. {cname} (cluster_id: {cid})")
        return "\n".join(lines)
    
    # Expanded device list patterns - catch all variations
    device_patterns = [
        'device list', 'devices list', 'device details', 'devices details',
        'list device', 'list devices', 'show device', 'show devices',
        'what device', 'what devices', 'what are the device', 'what are the devices',
        'available device', 'available devices', 'devices available',
        'all device', 'all devices', 'which device', 'which devices',
        'give me device', 'device live', 'devices live', 'how many device', 'how many devices'
    ]
    if query in ['device', 'devices'] or any(p in query for p in device_patterns):
        if not device_list:
            return "No devices available."
        by_cluster = {}
        for d in device_list:
            cname = d.get('cluster_name', 'Unknown')
            if cname not in by_cluster:
                by_cluster[cname] = []
            by_cluster[cname].append({'name': d.get('device_name', 'Unknown'), 'id': d.get('device_id', '')})
        lines = [f"Available devices ({len(device_list)}):"]
        device_num = 1
        for cname, devices in by_cluster.items():
            lines.append(f"\n{cname}:")
            for dev in devices:
                lines.append(f"{device_num}. {dev['name']} (id: {dev['id']})")
                device_num += 1
        return "\n".join(lines)
    
    vertical_patterns = ['vertical', 'verticals', 'vertical list']
    if any(p in query for p in vertical_patterns) and len(query) < 30:
        if not verticals:
            return "No verticals available."
        lines = [f"Available verticals ({len(verticals)}):"]
        for i, (vid, vname) in enumerate(verticals.items(), 1):
            lines.append(f"{i}. {vname} (vertical_id: {vid})")
        return "\n".join(lines)
    
    return None


# ==================== ACTION HANDLERS ====================

def handle_parameter_action(llm_result: Dict, device_list: List, df_devices: pd.DataFrame, user_message: str = "") -> tuple:
    """Handle parameter query action."""
    if llm_result.get('needs_device'):
        return llm_result.get('message', 'Which device would you like to check?'), {}
    if llm_result.get('needs_parameter'):
        device_name = llm_result.get('device_name', '')
        if device_name:
            return f"Which parameter would you like to see for {device_name}?", {}
        return 'Which parameter would you like to see?', {}
    
    device_id = llm_result.get('device_id')
    if not device_id:
        return "I couldn't identify the device. Could you please specify which device?", {}
    
    device_row = df_devices[df_devices['device_id'] == device_id]
    if device_row.empty:
        return f"There is no device with ID {device_id}. Please check the device ID and try again.", {}
    
    actual_device_name = device_row.iloc[0]['device_name']
    cluster_id = int(device_row.iloc[0]['cluster_id'])
    
    time_info = {}
    if llm_result.get('time_start') and llm_result.get('time_end'):
        time_info = {'start_time': llm_result['time_start'], 'end_time': llm_result['time_end']}
    else:
        time_info = get_default_time_range(7)
    
    parameter_name = llm_result.get('parameter', '')
    if not parameter_name:
        return f"Which parameter would you like to see for {actual_device_name}?", {}
    
    result = execute_parameter_query(
        device_id=device_id, device_name=actual_device_name, cluster_id=cluster_id,
        parameter_name=parameter_name, time_info=time_info
    )
    
    if result.get('success'):
        return format_parameter_response(result, user_message), result
    return result.get('message', 'Failed to get parameter data.'), {}


def handle_metrics_action(llm_result: Dict, device_list: List, df_devices: pd.DataFrame, user_message: str) -> tuple:
    """Handle metrics query action."""
    if llm_result.get('needs_device'):
        return llm_result.get('message', 'Which device would you like metrics for?'), {}
    
    device_id = llm_result.get('device_id')
    if not device_id:
        return "I couldn't identify the device. Could you please specify which device?", {}
    
    device_row = df_devices[df_devices['device_id'] == device_id]
    if device_row.empty:
        return f"There is no device with ID {device_id}. Please check the device ID and try again.", {}
    
    row = device_row.iloc[0]
    actual_device_name = row['device_name']
    cluster_id = int(row['cluster_id'])
    device_type = int(row['device_type']) if pd.notna(row['device_type']) else 0
    device_type_name = row.get('device_type_name', 'Unknown')
    
    time_info = {}
    if llm_result.get('time_start') and llm_result.get('time_end'):
        time_info = {'start_time': llm_result['time_start'], 'end_time': llm_result['time_end']}
    else:
        time_info = get_default_time_range(7)
    
    result = execute_metrics_query(
        device_id=device_id, device_name=actual_device_name, device_type=device_type,
        device_type_name=device_type_name, cluster_id=cluster_id, time_info=time_info, user_query=user_message
    )
    
    if result.get('success'):
        return format_metrics_response(result), result
    return result.get('message', 'Failed to calculate metrics.'), {}


def handle_status_action(llm_result: Dict, device_list: List, df_devices: pd.DataFrame, user_message: str = "") -> tuple:
    """Handle ON/OFF status query for devices."""
    from executor import execute_status_query, format_status_response
    
    if llm_result.get('needs_device'):
        return llm_result.get('message', 'Which device would you like to check status for?'), {}
    
    all_devices = llm_result.get('all_devices', False)
    device_type_filter = llm_result.get('device_type')
    device_id = llm_result.get('device_id')
    device_name = llm_result.get('device_name')
    
    time_info = {}
    if llm_result.get('time_start') and llm_result.get('time_end'):
        time_info = {'start_time': llm_result['time_start'], 'end_time': llm_result['time_end']}
    else:
        time_info = get_default_time_range(2)
    
    devices_to_query = []
    
    if all_devices and device_type_filter is not None:
        if device_type_filter != 1:
            return "ON/OFF status is only available for Chillers. Please specify a chiller device.", {}
        filtered = df_devices[df_devices['device_type'] == device_type_filter]
        if filtered.empty:
            return "No chillers found.", {}
        devices_to_query = filtered.to_dict('records')
    elif device_id:
        device_row = df_devices[df_devices['device_id'] == device_id]
        if device_row.empty:
            return f"There is no device with ID {device_id}. Please check the device ID and try again.", {}
        device_type = int(device_row.iloc[0]['device_type']) if pd.notna(device_row.iloc[0]['device_type']) else 0
        if device_type != 1:
            return f"ON/OFF status is only available for Chillers. {device_row.iloc[0]['device_name']} is not a chiller.", {}
        devices_to_query = [device_row.iloc[0].to_dict()]
    elif device_name:
        device_row = df_devices[df_devices['device_name'].str.lower() == device_name.lower()]
        if device_row.empty:
            device_row = df_devices[df_devices['device_name'].str.lower().str.contains(device_name.lower(), na=False)]
        if device_row.empty:
            return f"Device '{device_name}' not found.", {}
        chiller_rows = device_row[device_row['device_type'] == 1]
        if chiller_rows.empty:
            return f"ON/OFF status is only available for Chillers. No chiller found matching '{device_name}'.", {}
        devices_to_query = chiller_rows.to_dict('records')
    else:
        return "Please specify which chiller you want to check status for.", {}
    
    result = execute_status_query(devices=devices_to_query, time_info=time_info)
    
    if result.get('success'):
        return format_status_response(result, user_message), result
    return result.get('message', 'Failed to get status information.'), {}


def handle_dashboard_action(llm_result: Dict, device_list: List, df_devices: pd.DataFrame, redis_client=None) -> tuple:
    """Handle dashboard/chart generation for device status."""
    from executor import execute_dashboard_query
    
    if llm_result.get('needs_device'):
        return llm_result.get('message', 'Which device would you like to see dashboard for?'), {}
    
    all_devices = llm_result.get('all_devices', False)
    device_type_filter = llm_result.get('device_type')
    device_id = llm_result.get('device_id')
    device_name = llm_result.get('device_name')
    
    # Get chart customization from LLM (default to bar chart)
    chart_type = llm_result.get('chart_type', 'bar')
    chart_focus = llm_result.get('chart_focus', 'all')
    
    # Get time info
    time_info = {}
    if llm_result.get('time_start') and llm_result.get('time_end'):
        time_info = {'start_time': llm_result['time_start'], 'end_time': llm_result['time_end']}
    else:
        time_info = get_default_time_range(2)
    
    devices_to_query = []
    
    # CRITICAL: If device_name is just "chiller" or "chillers" without number, treat as all chillers
    if device_name and device_name.lower().strip() in ['chiller', 'chillers']:
        all_devices = True
        device_name = None
    
    # Determine which devices to query
    if all_devices:
        # All chillers
        if device_type_filter is None:
            device_type_filter = 1  # Default to chillers
        if device_type_filter != 1:
            return "Dashboard is only available for Chillers.", {}
        filtered = df_devices[df_devices['device_type'] == device_type_filter]
        if filtered.empty:
            return "No chillers found.", {}
        devices_to_query = filtered.to_dict('records')
    elif device_id:
        device_row = df_devices[df_devices['device_id'] == device_id]
        if device_row.empty:
            return f"Device ID {device_id} not found.", {}
        device_type = int(device_row.iloc[0]['device_type']) if pd.notna(device_row.iloc[0]['device_type']) else 0
        if device_type != 1:
            return f"Dashboard is only available for Chillers. {device_row.iloc[0]['device_name']} is not a chiller.", {}
        devices_to_query = [device_row.iloc[0].to_dict()]
    elif device_name:
        device_row = df_devices[df_devices['device_name'].str.lower() == device_name.lower()]
        if device_row.empty:
            device_row = df_devices[df_devices['device_name'].str.lower().str.contains(device_name.lower(), na=False)]
        if device_row.empty:
            return f"Device '{device_name}' not found.", {}
        chiller_rows = device_row[device_row['device_type'] == 1]
        if chiller_rows.empty:
            return f"Dashboard is only available for Chillers.", {}
        devices_to_query = chiller_rows.to_dict('records')
    else:
        # Default: all chillers
        filtered = df_devices[df_devices['device_type'] == 1]
        if filtered.empty:
            return "No chillers found.", {}
        devices_to_query = filtered.to_dict('records')
    
    # Execute dashboard query with chart customization
    result = execute_dashboard_query(
        devices=devices_to_query, 
        time_info=time_info, 
        redis_client=redis_client,
        chart_type=chart_type,
        chart_focus=chart_focus
    )
    
    if result.get('success'):
        if result.get('has_chart'):
            # Return chart data for frontend to display
            response = result.get('summary', 'Dashboard generated.')
            return response, {
                'type': 'dashboard',
                'has_chart': True,
                'chart_id': result.get('chart_id'),
                'chart_base64': result.get('chart_base64'),
                'total_power_kwh': result.get('total_power_kwh', 0),
                'total_cost': result.get('total_cost', 0)
            }
        else:
            # No chart, return text summary
            from executor import format_status_response
            return format_status_response({'success': True, 'data': result.get('data', []), 'time_info': time_info}), {}
    
    # Handle no data case - return proper message
    return result.get('message', 'Failed to generate dashboard.'), {}


def handle_report_action(llm_result: Dict, device_list: List, df_devices: pd.DataFrame, user_message: str) -> tuple:
    """Handle report generation action."""
    if llm_result.get('needs_device'):
        return llm_result.get('message', 'Which device would you like a report for?'), {}
    
    device_id = llm_result.get('device_id')
    device_name = llm_result.get('device_name')
    
    if not device_id:
        return "I couldn't identify the device. Could you please specify which device?", {}
    
    device_row = df_devices[df_devices['device_id'] == device_id]
    if device_row.empty:
        return f"Device '{device_name}' not found.", {}
    
    row = device_row.iloc[0]
    actual_device_name = row['device_name']
    cluster_id = int(row['cluster_id'])
    device_type = int(row['device_type']) if pd.notna(row['device_type']) else 1
    
    # Build time info
    time_start = llm_result.get('time_start')
    time_end = llm_result.get('time_end')
    
    # Clean up microseconds if present
    if time_start and '.' in time_start:
        time_start = time_start.split('.')[0]
    if time_end and '.' in time_end:
        time_end = time_end.split('.')[0]
    
    # If no valid time OR same start/end, use default (last 7 days for reports)
    if not time_start or not time_end or time_start == time_end:
        logging.info(f"⏱️ No valid time for report, using default (last 7 days)")
        time_info = get_default_time_range(7)
    else:
        time_info = {'start_time': time_start, 'end_time': time_end}
    
    # Get report_type and format from LLM result
    report_type = llm_result.get('report_type', 'hourly')  # Default: hourly
    report_format = llm_result.get('format', 'excel').lower()  # Default: excel, ensure lowercase
    
    logging.info(f"📋 Report Type: {report_type}, Format: {report_format}")
    
    result = execute_report_query(
        device_id=device_id, device_name=actual_device_name, cluster_id=cluster_id,
        device_type=device_type, time_info=time_info, user_query=user_message, redis_client=redis_client,
        report_type=report_type, report_format=report_format
    )
    
    if result.get('success'):
        # Show the time range used in response
        try:
            start_str = datetime.fromisoformat(time_info['start_time']).strftime('%b %d, %Y')
            end_str = datetime.fromisoformat(time_info['end_time']).strftime('%b %d, %Y')
            time_range_str = f"({start_str} to {end_str})"
        except:
            time_range_str = ""
        
        # Format-specific message
        actual_format = result.get('format', 'xlsx')
        format_name = actual_format.upper()
        if format_name == 'XLSX':
            format_name = 'Excel'
        elif format_name == 'PDF':
            format_name = 'PDF'
        elif format_name == 'DOCX':
            format_name = 'Word'
        
        # Check if format conversion was requested but fell back to Excel
        requested_format = report_format.lower()
        format_note = ""
        if requested_format != 'excel' and actual_format == 'xlsx':
            format_note = f"\n(Note: {requested_format.upper()} format requires additional libraries. Using Excel instead.)"
        
        response = f"Report generated for {actual_device_name} {time_range_str}\n\n"
        response += f"Rows: {result['rows']}\n"
        response += f"Size: {result['file_size']}\n"
        response += f"Format: {format_name}{format_note}\n\n"
        response += f"Click the download button to save your file."
        return response, result
    return result.get('message', 'Failed to generate report.'), {}


def handle_advisory_action(llm_result: Dict) -> tuple:
    """Handle advisory/maintenance query action."""
    topic = llm_result.get('topic', llm_result.get('message', 'maintenance'))
    result = execute_advisory_query(topic, rag_system)
    if result.get('success'):
        return result['message'], {}
    return result.get('message', 'Unable to provide advice at this time.'), {}


def handle_list_parameters_action(llm_result: Dict, device_list: List, df_devices: pd.DataFrame) -> tuple:
    """Handle list parameters action."""
    if llm_result.get('needs_device'):
        return llm_result.get('message', 'Which device would you like to see parameters for?'), {}
    
    device_id = llm_result.get('device_id')
    device_name = llm_result.get('device_name')
    
    if not device_id:
        return "Please specify which device you want to see parameters for.", {}
    
    device_row = df_devices[df_devices['device_id'] == device_id]
    if device_row.empty:
        return f"Device '{device_name}' not found.", {}
    
    actual_device_name = device_row.iloc[0]['device_name']
    cluster_id = int(device_row.iloc[0]['cluster_id'])
    
    return get_parameter_list_response(device_id, actual_device_name, cluster_id), {}


# ==================== OTHER ROUTES ====================

@app.route('/chat/clear', methods=['POST'])
def clear_chat():
    data = request.get_json()
    session_id = data.get('session_id')
    if not session_id:
        return jsonify({"error": "session_id required"}), 400
    success = clear_conversation_history(session_id)
    if success:
        return jsonify({"message": "Cleared", "session_id": session_id})
    return jsonify({"error": "Failed"}), 500


@app.route('/download_excel/<report_id>', methods=['GET'])
def download_excel(report_id):
    logging.info(f"Download: {report_id}")
    if redis_client:
        data = redis_client.get(f"excel:{report_id}")
        if data:
            excel_bytes = base64.b64decode(data)
            filename = request.args.get('filename', f'{report_id}.xlsx')
            return Response(
                excel_bytes,
                mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                headers={'Content-Disposition': f'attachment; filename={filename}'}
            )
    return jsonify({"error": "Not found"}), 404


@app.route('/download_chart/<chart_id>', methods=['GET'])
def download_chart(chart_id):
    """Download dashboard chart as PNG image."""
    logging.info(f"Chart Download: {chart_id}")
    if redis_client:
        data = redis_client.get(f"chart:{chart_id}")
        if data:
            chart_bytes = base64.b64decode(data)
            filename = request.args.get('filename', f'dashboard_{chart_id}.png')
            return Response(
                chart_bytes,
                mimetype='image/png',
                headers={'Content-Disposition': f'attachment; filename={filename}'}
            )
    return jsonify({"error": "Chart not found"}), 404


@app.route('/chart/<chart_id>', methods=['GET'])
def view_chart(chart_id):
    """View dashboard chart inline (for display in chat)."""
    logging.info(f"Chart View: {chart_id}")
    if redis_client:
        data = redis_client.get(f"chart:{chart_id}")
        if data:
            chart_bytes = base64.b64decode(data)
            return Response(
                chart_bytes,
                mimetype='image/png',
                headers={'Content-Disposition': 'inline'}
            )
    return jsonify({"error": "Chart not found"}), 404


@app.route('/health')
def health():
    return jsonify({
        "status": "healthy",
        "timestamp": datetime.now().isoformat(),
        "rag_chunks": len(rag_system.chunks),
        "redis": bool(redis_client),
        "architecture": "LLM Brain (No Keywords)"
    }), 200


@app.route('/')
def index():
    return jsonify({
        "message": "IoT Device Monitoring Assistant API",
        "version": "2.0.0 - LLM Brain Architecture"
    })


@app.route('/load_devices', methods=['POST'])
def load_devices():
    data = request.get_json()
    vertical_id = data.get('vertical_id')
    if not vertical_id:
        return jsonify({"error": "vertical_id required"}), 400
    df_devices = load_devices_for_vertical(vertical_id)
    if df_devices.empty:
        return jsonify({"devices": []}), 200
    devices_list = df_devices[['device_id', 'device_name', 'device_type', 'device_type_name', 'cluster_name', 'cluster_id']].to_dict('records')
    return jsonify({"devices": devices_list}), 200


@app.route('/clear_cache', methods=['POST'])
def clear_cache():
    data = request.get_json()
    vertical_id = data.get('vertical_id')
    with CACHE_LOCK:
        if vertical_id in VERTICAL_DEVICE_CACHE:
            del VERTICAL_DEVICE_CACHE[vertical_id]
        if vertical_id in VERTICAL_PARAM_CACHE:
            del VERTICAL_PARAM_CACHE[vertical_id]
        return jsonify({"message": "Cache cleared"}), 200


@app.route('/login', methods=['POST'])
def login():
    data = request.get_json() or {}
    username = data.get('username', '').strip()
    password = data.get('password', '').strip()
    
    if not username or not password:
        return jsonify({"success": False, "message": "Username and password required"}), 400

    user_data = authenticate_user(username, password)
    if not user_data:
        logging.warning(f"❌ Login failed: {username}")
        return jsonify({"success": False, "message": "Invalid username or password"}), 401

    try:
        vertical_id = int(user_data['vertical_id'])
    except Exception as e:
        logging.error(f"❌ Invalid vertical_id: {e}")
        return jsonify({"success": False, "message": "Server configuration error"}), 500

    logging.info(f"✅ Login: {username} → {user_data.get('vertical_name')} (vertical={vertical_id})")

    df_devices = load_devices_for_vertical(vertical_id)
    if not df_devices.empty:
        df_params = load_parameters_for_vertical(vertical_id, df_devices)
        logging.info(f"📦 Pre-loaded {len(df_devices)} devices, {len(df_params)} params")

    return jsonify({
        "success": True,
        "username": user_data.get('username'),
        "vertical_id": user_data.get('vertical_id'),
        "vertical_name": user_data.get('vertical_name')
    }), 200


if __name__ == '__main__':
    logging.info("STARTING FLASK SERVER (LLM Brain Architecture)")
    app.run(host='0.0.0.0', port=5000, debug=True)