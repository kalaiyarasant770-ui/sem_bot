
# executor.py
"""
Clean Data Executor - Contains ONLY data fetching and processing functions.
No detection, no classification, no keywords.
All original DB queries and JSON parsing preserved exactly.
"""

import json
import logging
import time
import re
import base64
import pandas as pd
import numpy as np
from datetime import datetime, timedelta
from dateutil.relativedelta import relativedelta
from typing import Dict, Any, Optional, List, Tuple
from sqlalchemy import text
from io import BytesIO
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment

from config import OPENAI_API_KEY, OPENAI_MODEL, TARIFF_RATE
from database import engine, get_tables_for_time_range, validate_generated_sql
from openai import OpenAI

# Initialize OpenAI client
openai_client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None

logging.info("✅ Executor module loaded")


# ==================== PARAMETER RESOLUTION ====================

def resolve_parameter_to_pin(cluster_id: int, device_id: int, parameter_name: str) -> Optional[Dict[str, Any]]:
    """
    Find pin number for a parameter name from datastream table.
    PRESERVED EXACTLY from parameter_query.py
    """
    logging.info(f"\n{'='*80}")
    logging.info(f"📌 PARAMETER → PIN RESOLUTION")
    logging.info(f"{'='*80}")
    logging.info(f"Cluster ID: {cluster_id}")
    logging.info(f"Device ID: {device_id}")
    logging.info(f"Parameter: {parameter_name}")
    
    sql = """
    SELECT pin, name, address
    FROM datastream
    WHERE cluster_Id = :cluster_id AND isdelete = 0
    ORDER BY pin
    """
    
    try:
        with engine.connect() as conn:
            result = conn.execute(text(sql), {"cluster_id": cluster_id}).fetchall()
        
        if not result:
            logging.warning(f"⚠️  No datastream found for cluster_id={cluster_id}")
            logging.info(f"{'='*80}\n")
            return None
        
        logging.info(f"Found {len(result)} datastream entries")
        
        # Collect all possible parameters for this device
        all_params = []
        
        for row in result:
            try:
                pin = row[0]
                address_json = row[2] if len(row) > 2 else None
            except IndexError:
                logging.warning(f"⚠️  Row has unexpected structure: {row}")
                continue
            
            if not address_json:
                continue
            
            try:
                address_array = json.loads(address_json)
                
                if not isinstance(address_array, list):
                    continue
                
                for address_obj in address_array:
                    if not isinstance(address_obj, dict):
                        continue
                    
                    obj_pin = address_obj.get('pin')
                    if obj_pin != pin:
                        continue
                    
                    # Check all address-X keys
                    address_keys = sorted([k for k in address_obj.keys() if k.startswith('address-')])
                    
                    for addr_key in address_keys:
                        addr_data = address_obj[addr_key]
                        
                        if not isinstance(addr_data, dict):
                            continue
                        
                        devices_list = addr_data.get('devices', [])
                        params_name = addr_data.get('params')
                        
                        # Check if this device is in the devices list
                        if isinstance(devices_list, list) and device_id in devices_list and params_name:
                            all_params.append({
                                'pin': pin,
                                'params': params_name,
                                'address_key': addr_key
                            })
                            logging.info(f"   Found: {pin} → {params_name} ({addr_key})")
            
            except json.JSONDecodeError:
                logging.warning(f"   ⚠️  Failed to parse JSON for pin {pin}")
                continue
        
        if not all_params:
            logging.warning(f"⚠️  No parameters found for device_id={device_id}")
            logging.info(f"{'='*80}\n")
            return None
        
        logging.info(f"\n📋 Available parameters for device {device_id}: {len(all_params)}")
        for p in all_params:
            logging.info(f"   - {p['params']} ({p['pin']})")
        
        # Use fuzzy matching to find parameter
        matched_param = _fuzzy_match_parameter(parameter_name, all_params)
        
        if matched_param:
            logging.info(f"\n✅ MATCHED:")
            logging.info(f"   Query parameter: '{parameter_name}'")
            logging.info(f"   Matched to: '{matched_param['params']}' ({matched_param['pin']})")
            logging.info(f"{'='*80}\n")
            return matched_param
        
        logging.warning(f"⚠️  No match found for '{parameter_name}'")
        logging.info(f"{'='*80}\n")
        return None
        
    except Exception as e:
        logging.error(f"❌ Failed to resolve parameter: {e}")
        logging.info(f"{'='*80}\n")
        return None


def _fuzzy_match_parameter(query_param: str, available_params: list) -> Optional[Dict[str, Any]]:
    """
    Fuzzy match parameter name to available parameters.
    PRESERVED EXACTLY from parameter_query.py
    """
    if not available_params:
        return None

    # Normalize helpers
    def normalize(s: str) -> str:
        return re.sub(r'[^a-z0-9\s]', '', (s or '').lower()).strip()

    query_norm = normalize(query_param)
    query_tokens = set(query_norm.split())

    candidates = []
    for p in available_params:
        name = p.get('params') or ''
        name_norm = normalize(name)
        candidates.append((p, name, name_norm, set(name_norm.split())))

    # 1) Exact normalized match
    for p, name, name_norm, toks in candidates:
        if query_norm == name_norm:
            return p

    # 2) Substring match
    for p, name, name_norm, toks in candidates:
        if query_norm in name_norm and len(query_norm) >= 2:
            return p

    # 3) Token containment
    small_stop = {'the', 'in', 'for', 'and', 'of', 'a', 'an', 'to', 'today'}
    query_tokens_filtered = {t for t in query_tokens if t and t not in small_stop}

    if query_tokens_filtered:
        best = None
        best_score = 0.0
        for p, name, name_norm, toks in candidates:
            if not toks:
                continue
            
            match_count = len(query_tokens_filtered & toks)
            score = match_count / max(len(query_tokens_filtered), 1)
            
            # Apply preference rules
            if 'power' in query_tokens_filtered and len(query_tokens_filtered) == 1:
                if 'average' in toks:
                    score += 0.5
                elif 'ryb' in toks or 'phase' in toks:
                    score -= 0.3
            
            if 'voltage' in query_tokens_filtered and len(query_tokens_filtered) == 1:
                if 'line' in toks:
                    score += 0.5
                elif 'ryb' in toks or 'phase' in toks:
                    score -= 0.3
            
            if score == best_score and best is not None:
                current_len = len(name.split())
                best_len = len(best['params'].split())
                if current_len < best_len:
                    best = p
                    best_score = score
            elif score > best_score:
                best_score = score
                best = p

        if best and best_score >= 0.4:
            logging.info(f"   ✅ Deterministic match: '{best['params']}' (score: {best_score:.2f})")
            return best

    # 4) LLM fallback
    if openai_client:
        try:
            params_list = [p['params'] for p in available_params]

            prompt = f"""Match the user's parameter name to the closest available parameter.

User asked for: "{query_param}"

Available parameters:
{json.dumps(params_list, indent=2)}

Return JSON:
{{
    "matched_param": "<exact parameter name from list>" or null,
    "confidence": <0.0 to 1.0>,
    "reasoning": "brief explanation"
}}"""
            response = openai_client.chat.completions.create(
                model=OPENAI_MODEL,
                messages=[{"role": "user", "content": prompt}],
                response_format={"type": "json_object"},
                temperature=0,
                max_tokens=150
            )
            result = json.loads(response.choices[0].message.content)
            
            matched_name = result.get('matched_param')
            confidence = result.get('confidence', 0.0)
            reasoning = result.get('reasoning', '')
            
            logging.info(f"   🤖 LLM Match: '{matched_name}' (confidence: {confidence:.2f})")
            logging.info(f"   Reasoning: {reasoning}")

            if matched_name and confidence > 0.6:
                for p in available_params:
                    if p['params'] == matched_name:
                        return p
        except Exception as e:
            logging.error(f"   ❌ LLM Fuzzy matching failed: {e}")

    return None


# ==================== DATA EXTRACTION ====================

def extract_parameter_values(device_id: int, pin: str, time_info: Dict[str, Any]) -> Optional[pd.DataFrame]:
    """
    Extract values for a specific pin from device_data/historical tables.
    PRESERVED EXACTLY from parameter_query.py
    """
    logging.info(f"\n{'='*80}")
    logging.info(f"📊 EXTRACTING PARAMETER VALUES")
    logging.info(f"{'='*80}")
    logging.info(f"Device ID: {device_id}")
    logging.info(f"Pin: {pin}")
    logging.info(f"Time range: {time_info.get('start_time')} to {time_info.get('end_time')}")
    
    tables = get_tables_for_time_range(time_info)
    if not tables:
        logging.error("❌ No tables found for time range")
        logging.info(f"{'='*80}\n")
        return None
    
    logging.info(f"📋 Querying {len(tables)} tables")
    
    all_data = []
    
    for idx, table in enumerate(tables, 1):
        logging.info(f"[{idx}/{len(tables)}] Querying {table}...")
        
        json_column = 'device_value' if table == "device_data" else 'raw_value'
        time_column = 'datetime' if table == "device_data" else 'updatedtime'
        
        sql = f"""
        SELECT 
            {time_column} as timestamp,
            JSON_UNQUOTE({json_column}->'$.{pin}') as value
        FROM {table}
        WHERE 
            device_id = :device_id
            AND {time_column} BETWEEN :start AND :end
        ORDER BY {time_column} ASC
        """
        
        params = {
            'device_id': device_id,
            'start': time_info['start_time'],
            'end': time_info['end_time']
        }
        
        try:
            with engine.connect() as conn:
                result = conn.execute(text(sql), params).fetchall()
            
            if result:
                df = pd.DataFrame(result, columns=['timestamp', 'value'])
                all_data.append(df)
                logging.info(f"   ✅ Fetched {len(df)} rows")
            else:
                logging.info(f"   ⚠️  No data")
        
        except Exception as e:
            if "doesn't exist" not in str(e):
                logging.error(f"   ❌ Error: {e}")
            else:
                logging.warning(f"   ⚠️  Table doesn't exist (skipping)")
            continue
    
    if not all_data:
        logging.error("❌ No data found in any table")
        logging.info(f"{'='*80}\n")
        return None
    
    df_combined = pd.concat(all_data, ignore_index=True)
    df_combined['timestamp'] = pd.to_datetime(df_combined['timestamp'])
    df_combined['value'] = pd.to_numeric(df_combined['value'], errors='coerce')
    df_combined = df_combined.dropna(subset=['value'])
    df_combined = df_combined.sort_values('timestamp')
    
    logging.info(f"✅ Total valid data points: {len(df_combined)}")
    logging.info(f"{'='*80}\n")
    
    return df_combined


def calculate_parameter_statistics(df: pd.DataFrame) -> Dict[str, Any]:
    """Calculate statistics for parameter values including when min/max occurred."""
    if df is None or df.empty:
        return None
    
    # Find the rows with min and max values
    min_idx = df['value'].idxmin()
    max_idx = df['value'].idxmax()
    
    min_row = df.loc[min_idx]
    max_row = df.loc[max_idx]
    
    stats = {
        'average': float(df['value'].mean()),
        'minimum': float(df['value'].min()),
        'maximum': float(df['value'].max()),
        'median': float(df['value'].median()),
        'data_points': len(df),
        'start_time': df['timestamp'].min().strftime('%Y-%m-%d %H:%M:%S'),
        'end_time': df['timestamp'].max().strftime('%Y-%m-%d %H:%M:%S'),
        # Add when min/max occurred
        'min_timestamp': min_row['timestamp'].strftime('%Y-%m-%d %H:%M:%S'),
        'max_timestamp': max_row['timestamp'].strftime('%Y-%m-%d %H:%M:%S')
    }
    
    logging.info(f"📊 Statistics:")
    logging.info(f"   Average: {stats['average']:.2f}")
    logging.info(f"   Min: {stats['minimum']:.2f} (at {stats['min_timestamp']})")
    logging.info(f"   Max: {stats['maximum']:.2f} (at {stats['max_timestamp']})")
    logging.info(f"   Median: {stats['median']:.2f}")
    logging.info(f"   Data points: {stats['data_points']}")
    
    return stats


# ==================== HELPER: FORMAT TIME RANGE ====================

def format_time_range_readable(time_info: Dict[str, Any]) -> str:
    """Format time_info into readable string like 'Dec 03, 2025 to Dec 05, 2025'."""
    start = time_info.get('start_time', '')
    end = time_info.get('end_time', '')
    
    start_str = 'N/A'
    end_str = 'N/A'
    
    try:
        if start:
            start_clean = start.split('.')[0].replace('Z', '')
            if 'T' in start_clean:
                dt = datetime.fromisoformat(start_clean)
            else:
                dt = datetime.strptime(start_clean, '%Y-%m-%d %H:%M:%S')
            start_str = dt.strftime('%b %d, %Y')
        if end:
            end_clean = end.split('.')[0].replace('Z', '')
            if 'T' in end_clean:
                dt = datetime.fromisoformat(end_clean)
            else:
                dt = datetime.strptime(end_clean, '%Y-%m-%d %H:%M:%S')
            end_str = dt.strftime('%b %d, %Y')
    except Exception as e:
        logging.warning(f"Time format error: {e}")
    
    return f"{start_str} to {end_str}"


# ==================== PARAMETER QUERY HANDLER ====================

def execute_parameter_query(
    device_id: int,
    device_name: str,
    cluster_id: int,
    parameter_name: str,
    time_info: Dict[str, Any]
) -> Dict[str, Any]:
    """
    Execute a parameter query and return results.
    LOGIC preserved from parameter_query.py handle_parameter_query
    """
    logging.info(f"\n{'='*80}")
    logging.info(f"🎯 EXECUTING PARAMETER QUERY")
    logging.info(f"{'='*80}")
    logging.info(f"Device: {device_name} (ID: {device_id})")
    logging.info(f"Cluster ID: {cluster_id}")
    logging.info(f"Parameter: {parameter_name}")
    
    # Default time range: Last 2 days
    if not time_info or not time_info.get('start_time'):
        end_time = datetime.now()
        start_time = end_time - timedelta(days=2)
        time_info = {
            'start_time': start_time.strftime('%Y-%m-%dT%H:%M:%S'),
            'end_time': end_time.strftime('%Y-%m-%dT%H:%M:%S')
        }
        logging.info(f"⏱️  Using default time: Last 1 week")
    
    # Step 1: Resolve parameter to pin
    param_info = resolve_parameter_to_pin(cluster_id, device_id, parameter_name)
    
    # Check for ambiguity
    if param_info and param_info.get('ambiguous'):
        alternatives = param_info.get('alternatives', [])
        message = f"Multiple parameters match '{parameter_name}'. Please specify:\n\n"
        message += "\n".join(f"{i}. {alt}" for i, alt in enumerate(alternatives, 1))
        logging.warning(f"⚠️ Ambiguous match")
        return {'success': False, 'message': message}
    
    if not param_info:
        # Get available parameters for error message
        available_params = get_available_parameters(cluster_id, device_id)
        available_msg = ""
        if available_params:
            # Show ALL available parameters, not just first 10
            available_msg = f"\n\nAvailable parameters for {device_name}:\n" + "\n".join(f"{i}. {p}" for i, p in enumerate(available_params, 1))
        
        logging.error(f"❌ Parameter not found")
        return {
            'success': False,
            'message': f"There is no parameter like '{parameter_name}' for {device_name}.{available_msg}"
        }
    
    # Step 2: Extract data
    df = extract_parameter_values(device_id, param_info['pin'], time_info)
    
    if df is None or df.empty:
        logging.error(f"❌ No data found for {param_info['params']}")
        
        # Context-aware no-data message
        start_time = time_info.get('start_time', '')
        end_time = time_info.get('end_time', '')
        
        if start_time and end_time:
            try:
                start_str = datetime.fromisoformat(start_time).strftime('%b %d, %Y')
                end_str = datetime.fromisoformat(end_time).strftime('%b %d, %Y')
                message = f"No data found for {param_info['params']} ({param_info['pin']}) from {start_str} to {end_str}."
            except:
                message = f"No data found for {param_info['params']} ({param_info['pin']}) in the specified time range."
        else:
            message = f"No data found for {param_info['params']} ({param_info['pin']}) in the last 2 months (default range)."
        
        return {'success': False, 'message': message}
    
    # Step 3: Calculate statistics
    stats = calculate_parameter_statistics(df)
    
    logging.info(f"✅ Parameter query completed successfully")
    logging.info(f"{'='*80}\n")
    
    return {
        'success': True,
        'parameter': param_info['params'],
        'pin': param_info['pin'],
        'statistics': stats,
        'device_name': device_name,
        'time_info': time_info,
        'message': None
    }


def get_available_parameters(cluster_id: int, device_id: int) -> List[str]:
    """Get list of available parameters for a device. Returns sorted unique list."""
    sql = """
    SELECT pin, name, address
    FROM datastream
    WHERE cluster_id = :cluster_id AND isdelete = 0
    """
    
    available_params = []
    try:
        with engine.connect() as conn:
            result = conn.execute(text(sql), {"cluster_id": cluster_id}).fetchall()
        
        for row in result:
            address_json = row[2]
            if address_json:
                try:
                    address_array = json.loads(address_json)
                    for addr_obj in address_array:
                        if isinstance(addr_obj, dict):
                            for key in addr_obj.keys():
                                if key.startswith('address-'):
                                    addr_data = addr_obj[key]
                                    if isinstance(addr_data, dict):
                                        devices = addr_data.get('devices', [])
                                        if device_id in devices:
                                            params = addr_data.get('params')
                                            if params:
                                                available_params.append(params)
                except:
                    pass
    except:
        pass
    
    # Remove duplicates and sort
    return sorted(list(set(available_params)))


# ==================== METRICS EXECUTION ====================

def execute_metrics_query(
    device_id: int,
    device_name: str,
    device_type: int,
    device_type_name: str,
    cluster_id: int,
    time_info: Dict[str, Any],
    user_query: str = "metrics"
) -> Dict[str, Any]:
    """
    Execute metrics calculation for a device.
    Uses EXACT same logic as chatbot.py handle_metrics_node (lines 729-850)
    """
    logging.info(f"\n{'='*80}")
    logging.info(f"📊 EXECUTING METRICS QUERY")
    logging.info(f"{'='*80}")
    logging.info(f"Device: {device_name} (ID: {device_id})")
    logging.info(f"Device Type: {device_type_name} ({device_type})")
    logging.info(f"Time: {time_info.get('start_time')} to {time_info.get('end_time')}")
    
    # Get tables for time range
    tables = get_tables_for_time_range(time_info)
    if not tables:
        return {
            'success': False,
            'message': "No data tables found for the specified time range."
        }
    
    # Check if this is a chiller (device_type == 1)
    is_chiller = device_type == 1
    
    if is_chiller:
        # Import chiller metrics calculator
        from chiller import calculate_device_metrics_with_llm
        
        # Use EXACT same SQL pattern as chatbot.py generate_sql_query()
        sql_queries = []
        for table in tables:
            json_column = 'device_value' if table == "device_data" else 'raw_value'
            time_column = 'datetime' if table == "device_data" else 'updatedtime'
            
            sql = f"""
                SELECT 
                    device_id,
                    {time_column},
                    JSON_UNQUOTE({json_column}->'$.V18') AS power,
                    JSON_UNQUOTE({json_column}->'$.V19') AS temp_in,
                    JSON_UNQUOTE({json_column}->'$.V20') AS temp_out
                FROM {table}
                WHERE 
                    device_id = :device_id
                    AND {time_column} BETWEEN :start AND :end
                    AND CAST(JSON_UNQUOTE({json_column}->'$.V18') AS DECIMAL(10,2)) > 5
                    AND ABS(
                            (CAST(JSON_UNQUOTE({json_column}->'$.V20') AS DECIMAL(10,2)) 
                            - CAST(JSON_UNQUOTE({json_column}->'$.V19') AS DECIMAL(10,2)))
                        ) / 1.8 > 0.7
                """
            sql_queries.append(sql)
        
        if not sql_queries:
            return {
                'success': False,
                'message': "No valid tables for metrics calculation."
            }
        
        # Execute SQL queries - same as chatbot.py lines 799-826
        params = {
            'device_id': device_id,
            'start': time_info['start_time'],
            'end': time_info['end_time']
        }
        
        dfs = []
        for idx, sql in enumerate(sql_queries, 1):
            logging.info(f"[{idx}/{len(sql_queries)}] Executing SQL...")
            
            validation = validate_generated_sql(sql, user_query)
            if not validation['is_valid']:
                logging.warning(f"   Validation failed: {validation['errors']}")
                continue
            
            try:
                with engine.connect() as connection:
                    result = connection.execute(text(sql), params).fetchall()
                if result:
                    df = pd.DataFrame(result)
                    dfs.append(df)
                    logging.info(f"   Retrieved {len(df)} rows")
                else:
                    logging.info(f"   No data")
            except Exception as e:
                if "doesn't exist" in str(e):
                    logging.warning(f"   Table missing (skipping)")
                else:
                    logging.error(f"   SQL error: {e}")
                continue
        
        if not dfs:
            # ✅ FIX: Show time range in no-data message
            time_range_str = format_time_range_readable(time_info)
            return {
                'success': False,
                'message': f"No data found for {device_name} from {time_range_str}."
            }
        
        df = pd.concat(dfs, ignore_index=True) if len(dfs) > 1 else dfs[0]
        logging.info(f"Total data: {len(df)} rows")
        
        # Calculate metrics - EXACT same call as chatbot.py lines 833-840
        metrics = calculate_device_metrics_with_llm(
            df=df,
            device_id=device_id,
            query=user_query,
            device_name=device_name,
            device_type=device_type,
            time_info=time_info
        )
        
        return {
            'success': True,
            'type': 'metrics',
            'data': metrics,
            'device_name': device_name,
            'time_start': time_info.get('start_time'),
            'time_end': time_info.get('end_time')
        }
    else:
        # Non-chiller devices - placeholder
        return {
            'success': False,
            'message': f"Metrics calculation is currently only available for Chiller devices. {device_name} is a {device_type_name}."
        }


# ==================== REPORT EXECUTION ====================

def execute_report_query(
    device_id: int,
    device_name: str,
    cluster_id: int,
    device_type: int,
    time_info: Dict[str, Any],
    user_query: str,
    redis_client,
    report_type: str = "hourly",
    report_format: str = "excel"
) -> Dict[str, Any]:
    """
    Generate report for a device.
    report_type: "hourly" (1 row per hour) or "full" (all rows)
    report_format: "excel", "pdf", or "doc"
    """
    is_full = report_type == "full"
    
    logging.info(f"\n{'='*80}")
    logging.info(f"📊 EXECUTING REPORT GENERATION")
    logging.info(f"{'='*80}")
    logging.info(f"Device: {device_name} (ID: {device_id})")
    logging.info(f"Time: {time_info.get('start_time')} to {time_info.get('end_time')}")
    logging.info(f"Report Type: {report_type} ({'ALL rows' if is_full else '1 row per hour'})")
    logging.info(f"Format: {report_format}")
    
    # Generate report based on type
    if is_full:
        from utils import generate_full_data_report_in_memory
        result = generate_full_data_report_in_memory(
            device_id=device_id,
            time_info=time_info,
            user_query=user_query,
            device_name=device_name,
            device_type=device_type,
            cluster_id=cluster_id
        )
    else:
        from utils import generate_excel_report_in_memory
        result = generate_excel_report_in_memory(
            device_id=device_id,
            time_info=time_info,
            user_query=user_query,
            device_name=device_name,
            device_type=device_type,
            cluster_id=cluster_id
        )
    
    if not result.get('success') or not result.get('excel_bytes'):
        # ✅ Include time range in error message so user knows what was searched
        try:
            start_dt = datetime.fromisoformat(time_info['start_time'])
            end_dt = datetime.fromisoformat(time_info['end_time'])
            start_str = start_dt.strftime('%b %d, %Y %H:%M')
            end_str = end_dt.strftime('%b %d, %Y %H:%M')
            time_range_msg = f"from {start_str} to {end_str}"
        except:
            time_range_msg = "in the specified time range"
        
        return {
            'success': False,
            'message': f"No data found for {device_name} {time_range_msg}."
        }
    
    # Store in Redis for download
    import uuid
    report_id = str(uuid.uuid4())[:8]
    
    excel_bytes = result['excel_bytes']
    
    # Convert to requested format
    if report_format == "pdf":
        from utils import convert_excel_to_pdf
        pdf_bytes = convert_excel_to_pdf(excel_bytes, device_name)
        if pdf_bytes:
            file_bytes = pdf_bytes
            file_ext = "pdf"
        else:
            # Fallback to excel if PDF conversion fails
            file_bytes = excel_bytes
            file_ext = "xlsx"
            logging.warning("⚠️ PDF conversion failed, using Excel format")
    elif report_format == "doc":
        from utils import convert_excel_to_doc
        doc_bytes = convert_excel_to_doc(excel_bytes, device_name)
        if doc_bytes:
            file_bytes = doc_bytes
            file_ext = "docx"
        else:
            file_bytes = excel_bytes
            file_ext = "xlsx"
            logging.warning("⚠️ DOC conversion failed, using Excel format")
    else:
        file_bytes = excel_bytes
        file_ext = "xlsx"
    
    if redis_client:
        file_b64 = base64.b64encode(file_bytes).decode('utf-8')
        redis_client.setex(f"excel:{report_id}", 3600, file_b64)  # Expire in 1 hour
    
    # Format filename
    start_date = datetime.fromisoformat(time_info['start_time']).strftime('%Y%m%d')
    end_date = datetime.fromisoformat(time_info['end_time']).strftime('%Y%m%d')
    type_suffix = "_full" if is_full else ""
    filename = f"{device_name.replace(' ', '_')}_{start_date}_{end_date}{type_suffix}.{file_ext}"
    
    logging.info(f"✅ Report generated: {filename} ({result.get('row_count', 0)} rows)")
    
    return {
        'success': True,
        'download_ready': True,
        'report_id': report_id,
        'download_filename': filename,
        'rows': result.get('row_count', 0),
        'file_size': f"{len(file_bytes) / 1024:.1f} KB",
        'report_type': report_type,
        'format': file_ext
    }


# ==================== LIST OPERATIONS ====================

def get_device_list_response(devices: List[Dict]) -> str:
    """Format device list as a response with numbered list grouped by cluster."""
    if not devices:
        return "No devices found in this vertical."
    
    # Group by cluster
    by_cluster = {}
    for d in devices:
        cname = d.get('cluster_name', 'Unknown')
        if cname not in by_cluster:
            by_cluster[cname] = []
        by_cluster[cname].append({
            'name': d.get('device_name', 'Unknown'),
            'id': d.get('device_id', '')
        })
    
    lines = [f"Available devices ({len(devices)}):"]
    device_num = 1
    
    for cname, devs in by_cluster.items():
        lines.append(f"\n{cname}:")
        for dev in devs:
            lines.append(f"{device_num}. {dev['name']} (id: {dev['id']})")
            device_num += 1
    
    return "\n".join(lines)


def get_parameter_list_response(device_id: int, device_name: str, cluster_id: int) -> str:
    """Format parameter list as a response."""
    params = get_available_parameters(cluster_id, device_id)
    
    if not params:
        return f"No parameters found for {device_name}."
    
    # Remove duplicates
    params = list(set(params))
    
    response = f"Parameters for {device_name}:\n\n"
    for i, p in enumerate(sorted(params), 1):
        response += f"{i}. {p}\n"
    
    return response


# ==================== ADVISORY EXECUTION ====================

def execute_advisory_query(topic: str, rag_system) -> Dict[str, Any]:
    """
    Get maintenance advice using RAG system.
    """
    logging.info(f"\n{'='*80}")
    logging.info(f"📚 EXECUTING ADVISORY QUERY")
    logging.info(f"{'='*80}")
    logging.info(f"Topic: {topic}")
    
    # Search RAG system
    rag_results = []
    if rag_system:
        rag_results = rag_system.search(topic, top_k=3)
        logging.info(f"   Found {len(rag_results)} relevant chunks")
    
    context = ""
    if rag_results:
        context = "\n\nRelevant Documentation:\n"
        for i, result in enumerate(rag_results, 1):
            context += f"{i}. {result['text'][:200]}...\n"
    
    # Generate advice using LLM
    if not openai_client:
        return {
            'success': False,
            'message': "AI service not available for generating advice."
        }
    
    prompt = f"""Provide brief maintenance advice in NUMBERED LIST format.

User Query: {topic}
{context}

Instructions:
- Return numbered list: "1. ", "2. ", "3. "
- Maximum 5 points
- Be GENERAL maintenance advice (NOT device-specific)
- Focus on best practices, seasonal tips, operational optimization
- Be concise and practical"""

    try:
        response = openai_client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=[{"role": "user", "content": prompt}],
            temperature=0.7,
            max_tokens=500
        )
        
        advice = response.choices[0].message.content
        
        return {
            'success': True,
            'message': advice
        }
    except Exception as e:
        logging.error(f"❌ Advisory generation failed: {e}")
        return {
            'success': False,
            'message': "Failed to generate maintenance advice. Please try again."
        }


# ==================== STATUS QUERY (ON/OFF Duration) ====================

def execute_status_query(
    devices: List[Dict],
    time_info: Dict[str, Any]
) -> Dict[str, Any]:
    """
    Calculate ON/OFF duration for devices based on Motor Amps.
    Also calculates power consumption and cost using PANEL-BASED method (device 1211).
    
    For Chillers (device_type=1): ON when V18 (Motor Amps) > 10
    Energy from Chiller Panel (device_id=1211), V1 pin
    
    Database structure:
    - device_data: device_id, datetime, device_value (JSON)
    - historical_data_minute: device_id, updatedtime, raw_value (JSON)
    - historical_data_minute_YYYY_MM: device_id, updatedtime, raw_value (JSON)
    
    Returns duration in minutes, power consumed, and cost for each device.
    """
    logging.info(f"\n{'='*80}")
    logging.info(f"EXECUTING STATUS QUERY")
    logging.info(f"{'='*80}")
    logging.info(f"Devices: {len(devices)}")
    logging.info(f"Time range: {time_info.get('start_time')} to {time_info.get('end_time')}")
    
    results = []
    
    # Pin to check for ON/OFF status (Motor Amps for Chillers)
    status_pin = 'V18'
    threshold = 10.0
    
    for device in devices:
        device_id = device.get('device_id')
        device_name = device.get('device_name')
        device_type = device.get('device_type', 0)
        
        logging.info(f"\nProcessing: {device_name} (ID: {device_id}, Type: {device_type})")
        
        try:
            tables = get_tables_for_time_range(time_info)
            
            all_data = []
            for table in tables:
                # Different column names for different tables
                if table == 'device_data':
                    time_col = 'datetime'
                    value_col = 'device_value'
                else:
                    time_col = 'updatedtime'
                    value_col = 'raw_value'
                
                sql = f"""
                SELECT device_id, {time_col} as timestamp, {value_col} as json_value
                FROM {table}
                WHERE device_id = :device_id
                AND {value_col} IS NOT NULL
                AND {value_col} != ''
                AND {value_col} != '0'
                AND {time_col} BETWEEN :start_time AND :end_time
                ORDER BY {time_col} ASC
                """
                
                try:
                    with engine.connect() as conn:
                        df = pd.read_sql(
                            text(sql),
                            conn,
                            params={
                                'device_id': device_id,
                                'start_time': time_info['start_time'],
                                'end_time': time_info['end_time']
                            }
                        )
                    if not df.empty:
                        logging.info(f"   Table {table}: {len(df)} rows")
                        all_data.append(df)
                except Exception as e:
                    if "doesn't exist" in str(e).lower() or "unknown" in str(e).lower():
                        logging.warning(f"   Table {table} doesn't exist (skipping)")
                    else:
                        logging.warning(f"   Table {table} error: {e}")
                    continue
            
            if not all_data:
                logging.warning(f"   No data found for {device_name}")
                results.append({
                    'device_id': device_id,
                    'device_name': device_name,
                    'on_minutes': 0,
                    'off_minutes': 0,
                    'total_minutes': 0,
                    'power_consumed_kwh': 0,
                    'power_cost': 0,
                    'no_data': True
                })
                continue
            
            # Combine all data
            df_combined = pd.concat(all_data, ignore_index=True)
            df_combined = df_combined.drop_duplicates(subset=['timestamp'])
            df_combined = df_combined.sort_values('timestamp')
            
            # Extract V18 (Motor Amps) value from JSON
            def extract_pin_value(json_str, pin):
                """Extract pin value from JSON string."""
                if not json_str or json_str == '0':
                    return None
                try:
                    if isinstance(json_str, str):
                        data = json.loads(json_str)
                    else:
                        data = json_str
                    value = data.get(pin)
                    if value is not None:
                        return float(value)
                except:
                    pass
                return None
            
            df_combined['motor_amps'] = df_combined['json_value'].apply(
                lambda x: extract_pin_value(x, status_pin)
            )
            
            # Drop rows with no valid motor amps value
            df_with_status = df_combined.dropna(subset=['motor_amps'])
            
            if df_with_status.empty:
                logging.warning(f"   No valid {status_pin} data for {device_name}")
                results.append({
                    'device_id': device_id,
                    'device_name': device_name,
                    'on_minutes': 0,
                    'off_minutes': 0,
                    'total_minutes': 0,
                    'power_consumed_kwh': 0,
                    'power_cost': 0,
                    'no_data': True
                })
                continue
            
            # Calculate ON/OFF status for each minute
            # ON when motor_amps > threshold
            df_with_status = df_with_status.copy()
            df_with_status['is_on'] = df_with_status['motor_amps'] > threshold
            
            # Count minutes ON and OFF
            on_count = df_with_status['is_on'].sum()
            off_count = len(df_with_status) - on_count
            total_count = len(df_with_status)
            
            logging.info(f"   Data points: {total_count}")
            logging.info(f"   ON: {on_count} mins, OFF: {off_count} mins")
            
            # ✅ Calculate power consumption using PANEL-BASED method (same as metrics)
            # Only for chillers (device_type == 1)
            power_consumed = 0.0
            power_cost = 0.0
            
            if device_type == 1 and on_count > 0:
                # Filter to only ON data points for panel energy calculation
                df_on = df_with_status[df_with_status['is_on']].copy()
                
                if not df_on.empty:
                    logging.info(f"   Calculating panel-based energy for {on_count} ON minutes...")
                    power_consumed, power_cost, intervals = _estimate_energy_from_panel_for_status(
                        df_on, device_id, time_info
                    )
                    logging.info(f"   Power consumed: {power_consumed:.3f} kWh, Cost: ₹{power_cost:.2f}")
            
            results.append({
                'device_id': device_id,
                'device_name': device_name,
                'on_minutes': int(on_count),
                'off_minutes': int(off_count),
                'total_minutes': int(total_count),
                'power_consumed_kwh': round(power_consumed, 3),
                'power_cost': round(power_cost, 2),
                'no_data': False
            })
            
        except Exception as e:
            logging.error(f"   Error processing {device_name}: {e}")
            import traceback
            traceback.print_exc()
            results.append({
                'device_id': device_id,
                'device_name': device_name,
                'on_minutes': 0,
                'off_minutes': 0,
                'total_minutes': 0,
                'power_consumed_kwh': 0,
                'power_cost': 0,
                'error': str(e)
            })
    
    logging.info(f"\nStatus query completed for {len(results)} devices")
    logging.info(f"{'='*80}\n")
    
    return {
        'success': True,
        'data': results,
        'time_info': time_info
    }


def _estimate_energy_from_panel_for_status(df: pd.DataFrame, device_id: int, time_info: Dict[str, Any]) -> tuple:
    """
    Panel-based energy calculation for status query.
    Uses Chiller Panel (device_id=1211) V1 readings.
    
    Same logic as chiller.py _estimate_energy_from_panel but adapted for status query.
    """
    logging.info(f"\n{'='*60}")
    logging.info(f"PANEL-BASED ENERGY CALCULATION (STATUS)")
    logging.info(f"Device ID: {device_id} (Chiller)")
    logging.info(f"Panel Device: 1211")
    logging.info(f"{'='*60}")
    
    if df.empty or len(df) < 2:
        logging.warning(f"Insufficient data points: {len(df)}")
        return 0.0, 0.0, 0
    
    # Determine time column
    time_column = 'timestamp'
    df = df.sort_values(time_column).copy()
    
    df['device_time'] = pd.to_datetime(df[time_column])
    df['device_time_rounded'] = df['device_time'].dt.floor('min')
    
    timestamps = df['device_time_rounded'].unique()
    timestamps = sorted(timestamps)
    
    logging.info(f"Chiller ON data points: {len(timestamps)}")
    logging.info(f"Time range: {timestamps[0]} to {timestamps[-1]}")
    
    # Build intervals from consecutive timestamps
    intervals = []
    for i in range(len(timestamps) - 1):
        start_time = timestamps[i]
        end_time = timestamps[i + 1]
        intervals.append((start_time, end_time))
    
    logging.info(f"Total intervals to process: {len(intervals)}")
    
    # Get tables for panel data
    tables = get_tables_for_time_range(time_info)
    if not tables:
        logging.warning(f"No tables available for panel device")
        return 0.0, 0.0, 0
    
    # Fetch all panel data for time range
    logging.info(f"Fetching panel data from device 1211...")
    panel_data = []
    
    for table in tables:
        json_column = 'device_value' if table == "device_data" else 'raw_value'
        time_column_panel = 'datetime' if table == "device_data" else 'updatedtime'
        
        sql = f"""
        SELECT {time_column_panel} as timestamp, {json_column}
        FROM {table}
        WHERE device_id = 1211
        AND {time_column_panel} >= :start_time
        AND {time_column_panel} <= :end_time
        ORDER BY {time_column_panel} ASC
        """
        
        try:
            with engine.connect() as conn:
                result = conn.execute(text(sql), {
                    'start_time': df['device_time'].min().strftime('%Y-%m-%d %H:%M:%S'),
                    'end_time': df['device_time'].max().strftime('%Y-%m-%d %H:%M:%S')
                }).fetchall()
            
            if result:
                for row in result:
                    try:
                        json_str = row[1]
                        if json_str:
                            json_data = json.loads(json_str) if isinstance(json_str, str) else json_str
                            if isinstance(json_data, dict):
                                v1_value = float(json_data.get('V1', 0))
                                timestamp = pd.to_datetime(row[0]).floor('min')
                                panel_data.append({'timestamp': timestamp, 'V1': v1_value})
                    except (json.JSONDecodeError, ValueError, TypeError) as e:
                        continue
                
                logging.info(f"   Fetched {len(panel_data)} panel readings from {table}")
        
        except Exception as e:
            if "doesn't exist" not in str(e):
                logging.error(f"   Error querying {table}: {e}")
            continue
    
    if not panel_data:
        logging.warning(f"No panel data found")
        return 0.0, 0.0, 0
    
    panel_df = pd.DataFrame(panel_data)
    panel_df = panel_df.drop_duplicates(subset=['timestamp']).set_index('timestamp').sort_index()
    
    logging.info(f"Panel DataFrame ready: {len(panel_df)} unique timestamps")
    
    # Calculate energy for each interval
    total_energy_kwh = 0.0
    intervals_processed = 0
    
    for idx, (start_time, end_time) in enumerate(intervals, 1):
        v1_start = None
        v1_end = None
        
        try:
            mask = (panel_df.index >= start_time) & (panel_df.index <= end_time)
            interval_data = panel_df[mask]
            
            if not interval_data.empty:
                # Filter to same day
                valid_data = []
                for ts in interval_data.index:
                    if (ts.year == start_time.year and 
                        ts.month == start_time.month and 
                        ts.day == start_time.day):
                        valid_data.append(ts)
                
                if valid_data:
                    interval_data = interval_data.loc[valid_data]
                else:
                    interval_data = pd.DataFrame()
            
            if not interval_data.empty and len(interval_data) >= 2:
                v1_start = interval_data['V1'].iloc[0]
                v1_end = interval_data['V1'].iloc[-1]
            else:
                continue
                
        except Exception as e:
            continue
        
        consumption_diff = v1_end - v1_start
        
        if consumption_diff <= 0:
            continue
        
        consumption_kwh = consumption_diff / 1000
        total_energy_kwh += consumption_kwh
        intervals_processed += 1

    total_cost_inr = total_energy_kwh * TARIFF_RATE
    
    logging.info(f"\nPANEL ENERGY CALCULATION COMPLETE")
    logging.info(f"   Processed intervals: {intervals_processed}/{len(intervals)}")
    logging.info(f"   Total Energy: {total_energy_kwh:.3f} kWh")
    logging.info(f"   Total Cost: ₹{total_cost_inr:.2f}")
    logging.info(f"{'='*60}\n")
    
    return total_energy_kwh, total_cost_inr, intervals_processed


def format_status_response(result: Dict[str, Any], user_query: str = "") -> str:
    """Format status query result as human-readable response.
    
    Smart formatting based on query type:
    - "which chiller was running?" → Answer with only running chillers
    - "is chiller X running?" → Answer YES/NO with details
    - "chillers status" → Show all with ON/OFF durations
    """
    if not result.get('success'):
        return result.get('message', 'Status query failed.')
    
    data = result.get('data', [])
    time_info = result.get('time_info', {})
    
    if not data:
        return "No status data available."
    
    def format_duration(minutes: int) -> str:
        """Convert minutes to days/hours/minutes format.
        Examples:
        - 90 mins → 1 hr 30 mins
        - 1500 mins → 1 day 1 hr 20 mins
        - 10080 mins → 1 week
        - 10934 mins → 1 week 14 hrs 14 mins
        """
        if minutes == 0:
            return "0 mins"
        
        # Define time units in minutes
        MINUTES_PER_HOUR = 60
        MINUTES_PER_DAY = 60 * 24  # 1440
        MINUTES_PER_WEEK = 60 * 24 * 7  # 10080
        MINUTES_PER_MONTH = 60 * 24 * 30  # 43200 (approximate)
        
        parts = []
        remaining = minutes
        
        # Months (if >= 30 days)
        if remaining >= MINUTES_PER_MONTH:
            months = remaining // MINUTES_PER_MONTH
            remaining = remaining % MINUTES_PER_MONTH
            parts.append(f"{months} month{'s' if months > 1 else ''}")
        
        # Weeks (if >= 7 days and less than a month)
        if remaining >= MINUTES_PER_WEEK:
            weeks = remaining // MINUTES_PER_WEEK
            remaining = remaining % MINUTES_PER_WEEK
            parts.append(f"{weeks} week{'s' if weeks > 1 else ''}")
        
        # Days
        if remaining >= MINUTES_PER_DAY:
            days = remaining // MINUTES_PER_DAY
            remaining = remaining % MINUTES_PER_DAY
            parts.append(f"{days} day{'s' if days > 1 else ''}")
        
        # Hours
        if remaining >= MINUTES_PER_HOUR:
            hours = remaining // MINUTES_PER_HOUR
            remaining = remaining % MINUTES_PER_HOUR
            parts.append(f"{hours} hr{'s' if hours > 1 else ''}")
        
        # Minutes - ALWAYS include if there are remaining minutes
        if remaining > 0:
            parts.append(f"{int(remaining)} min{'s' if remaining > 1 else ''}")
        
        # Return all parts (no truncation - show full duration)
        return " ".join(parts) if parts else "0 mins"
    
    # Format time range for display
    start = time_info.get('start_time', 'N/A')
    end = time_info.get('end_time', 'N/A')
    start_formatted = start
    end_formatted = end
    
    if start != 'N/A':
        try:
            start_clean = start.split('.')[0].replace('Z', '')
            if 'T' in start_clean:
                dt = datetime.fromisoformat(start_clean)
            else:
                dt = datetime.strptime(start_clean, '%Y-%m-%d %H:%M:%S')
            start_formatted = dt.strftime('%d-%b-%Y %H:%M')
        except:
            start_formatted = start[:16].replace('T', ' ')
    
    if end != 'N/A':
        try:
            end_clean = end.split('.')[0].replace('Z', '')
            if 'T' in end_clean:
                dt = datetime.fromisoformat(end_clean)
            else:
                dt = datetime.strptime(end_clean, '%Y-%m-%d %H:%M:%S')
            end_formatted = dt.strftime('%d-%b-%Y %H:%M')
        except:
            end_formatted = end[:16].replace('T', ' ')
    
    time_range_str = f"Time range: {start_formatted} to {end_formatted}"
    
    # ✅ Detect query type for smart response formatting
    query_lower = user_query.lower() if user_query else ""
    
    # Check if it's a "which chiller was running" type question
    is_which_running_query = any(phrase in query_lower for phrase in [
        'which chiller', 'which was running', 'which is running', 
        'which one running', 'which one was running'
    ])
    
    # Check if it's a "is chiller X running" yes/no question
    is_yes_no_query = any(phrase in query_lower for phrase in [
        'is chiller', 'was chiller', 'is the chiller', 'was the chiller',
        'did chiller', 'does chiller'
    ]) and any(word in query_lower for word in ['running', 'on', 'working', 'ran'])
    
    # Separate running and not running chillers
    running_chillers = []
    not_running_chillers = []
    
    for item in data:
        device_name = item.get('device_name', 'Unknown')
        on_minutes = item.get('on_minutes', 0)
        off_minutes = item.get('off_minutes', 0)
        
        if item.get('no_data') or item.get('error'):
            not_running_chillers.append((device_name, 0, 0, True))  # no_data=True
        elif on_minutes > 0:
            running_chillers.append((device_name, on_minutes, off_minutes, False))
        else:
            not_running_chillers.append((device_name, on_minutes, off_minutes, False))
    
    response_lines = []
    
    # ✅ Format based on query type
    if is_which_running_query:
        # Answer: "Which chiller was running?" - Show only running ones
        if running_chillers:
            if len(running_chillers) == 1:
                name, on_mins, off_mins, _ = running_chillers[0]
                # Find power data for this device
                device_data = next((d for d in data if d.get('device_name') == name), {})
                power_kwh = device_data.get('power_consumed_kwh', 0)
                power_cost = device_data.get('power_cost', 0)
                
                response_lines.append(f"{name} was running during this time.\n")
                response_lines.append(f"ON Duration: {format_duration(on_mins)}")
                if power_kwh > 0:
                    response_lines.append(f"Power Consumed: {power_kwh:.3f} kWh")
                    response_lines.append(f"Power Cost: ₹{power_cost:.2f}")
            else:
                names = [r[0] for r in running_chillers]
                response_lines.append(f"{', '.join(names)} were running during this time.\n")
                response_lines.append("Running Details:")
                for i, (name, on_mins, off_mins, _) in enumerate(running_chillers, 1):
                    device_data = next((d for d in data if d.get('device_name') == name), {})
                    power_kwh = device_data.get('power_consumed_kwh', 0)
                    power_cost = device_data.get('power_cost', 0)
                    
                    response_lines.append(f"\n{i}. {name}:")
                    response_lines.append(f"   ON: {format_duration(on_mins)}, OFF: {format_duration(off_mins)}")
                    if power_kwh > 0:
                        response_lines.append(f"   Power Consumed: {power_kwh:.3f} kWh")
                        response_lines.append(f"   Power Cost: ₹{power_cost:.2f}")
        else:
            response_lines.append("No chillers were running during this time period.")
        
        response_lines.append(f"\n{time_range_str}")
    
    elif is_yes_no_query and len(data) == 1:
        # Answer: "Is chiller 3 running?" - YES/NO response
        item = data[0]
        device_name = item.get('device_name', 'Unknown')
        on_minutes = item.get('on_minutes', 0)
        off_minutes = item.get('off_minutes', 0)
        power_kwh = item.get('power_consumed_kwh', 0)
        power_cost = item.get('power_cost', 0)
        
        if item.get('no_data') or item.get('error'):
            response_lines.append(f"No data available for {device_name} in this time period.")
        elif on_minutes > 0:
            response_lines.append(f"Yes, {device_name} was running.\n")
            response_lines.append(f"ON Duration: {format_duration(on_minutes)}")
            if off_minutes > 0:
                response_lines.append(f"OFF Duration: {format_duration(off_minutes)}")
            if power_kwh > 0:
                response_lines.append(f"Power Consumed: {power_kwh:.3f} kWh")
                response_lines.append(f"Power Cost: ₹{power_cost:.2f}")
        else:
            response_lines.append(f"No, {device_name} was not running during this time period.")
            response_lines.append(f"OFF Duration: {format_duration(off_minutes)}")
        
        response_lines.append(f"\n{time_range_str}")
    
    else:
        # Standard format: Show all chillers with ON/OFF durations + power consumption
        response_lines.append("ON/OFF Status:\n")
        
        for item in data:
            device_name = item.get('device_name', 'Unknown')
            
            if item.get('no_data') or item.get('error'):
                response_lines.append(f"{device_name}:")
                response_lines.append("No data available\n")
            else:
                on_duration = format_duration(item.get('on_minutes', 0))
                off_duration = format_duration(item.get('off_minutes', 0))
                power_kwh = item.get('power_consumed_kwh', 0)
                power_cost = item.get('power_cost', 0)
                
                response_lines.append(f"{device_name}:")
                response_lines.append(f"ON: {on_duration}, OFF: {off_duration}")
                if power_kwh > 0:
                    response_lines.append(f"Power Consumed: {power_kwh:.3f} kWh")
                    response_lines.append(f"Power Cost: ₹{power_cost:.2f}")
                response_lines.append("")  # Empty line between devices
        
        response_lines.append(time_range_str)
    
    return "\n".join(response_lines)


# ==================== FORMAT RESPONSE ====================

def format_parameter_response(result: Dict[str, Any], user_query: str = "") -> str:
    """
    Format parameter query result as a human-readable response.
    Shows timestamps for min/max only if user asked "when" or "highest/lowest".
    """
    if not result.get('success'):
        return result.get('message', 'Query failed.')
    
    stats = result.get('statistics', {})
    device_name = result.get('device_name', 'Unknown')
    param_name = result.get('parameter', 'Unknown')
    
    # Check if user asked for "when" timestamps
    query_lower = user_query.lower() if user_query else ""
    show_timestamps = any(word in query_lower for word in ['when', 'highest', 'lowest', 'maximum', 'minimum', 'peak', 'min', 'max'])
    
    response = f"{param_name} for {device_name}:\n\n"
    response += f"Average: {stats.get('average', 0):.2f}\n"
    
    if show_timestamps:
        # Show timestamps when user asks for when/highest/lowest
        response += f"Minimum: {stats.get('minimum', 0):.2f} (at {stats.get('min_timestamp', 'N/A')})\n"
        response += f"Maximum: {stats.get('maximum', 0):.2f} (at {stats.get('max_timestamp', 'N/A')})\n"
    else:
        # Normal response without timestamps
        response += f"Minimum: {stats.get('minimum', 0):.2f}\n"
        response += f"Maximum: {stats.get('maximum', 0):.2f}\n"
    
    response += f"Median: {stats.get('median', 0):.2f}\n\n"
    response += f"Data from {stats.get('start_time', 'N/A')} to {stats.get('end_time', 'N/A')}\n"
    response += f"Based on {stats.get('data_points', 0):,} data points"
    
    return response


def format_metrics_response(result: Dict[str, Any], time_info: Dict[str, Any] = None) -> str:
    """
    Format metrics result as a human-readable response.
    Time format: DD-Mon-YYYY HH:MM (no seconds, no IST)
    """
    if not result.get('success'):
        return result.get('message', 'Metrics calculation failed.')
    
    metrics = result.get('data', {})
    device_name = result.get('device_name', 'Unknown')
    
    # Handle both dict and string data
    if isinstance(metrics, str):
        return metrics
    
    # Safety checks - same as chatbot.py
    if not metrics or (isinstance(metrics, dict) and metrics.get('error')):
        return f"No valid data available for {device_name} in the specified time range. Please check the device or try a different time period."
    
    required_keys = ['device_id', 'cop', 'eer', 'cooling_capacity_tr', 'average_power_kw', 'energy_cost_inr']
    missing_keys = [k for k in required_keys if k not in metrics]
    if missing_keys:
        logging.error(f"❌ Missing metrics keys: {missing_keys}")
        return f"Failed to calculate metrics for {device_name}. Incomplete data available."
    
    # Format values - same as chatbot.py
    cop_value = f"{metrics.get('cop', 0):.3f}" if metrics.get('cop') is not None else 'N/A'
    eer_value = f"{metrics.get('eer', 0):.3f}" if metrics.get('eer') is not None else 'N/A'
    cooling_capacity = f"{metrics.get('cooling_capacity_tr', 0):.3f}" if metrics.get('cooling_capacity_tr') is not None else 'N/A'
    avg_power = f"{metrics.get('average_power_kw', 0):.3f}" if metrics.get('average_power_kw') is not None else 'N/A'
    energy_consumed = f"{metrics.get('energy_consumed_kwh', 0):.3f}" if metrics.get('energy_consumed_kwh') is not None else 'N/A'
    energy_cost = f"₹{metrics.get('energy_cost_inr', 0):.2f}" if metrics.get('energy_cost_inr') is not None else 'N/A'
    run_time = f"{metrics.get('run_time_hours', 0):.2f}" if metrics.get('run_time_hours') is not None else 'N/A'
    efficiency_note = metrics.get('efficiency_note', '')
    
    # Get readable time - try multiple sources
    start_iso = metrics.get('start_time', '')
    end_iso = metrics.get('end_time', '')
    
    # If not in metrics, try from time_info passed separately
    if not start_iso and time_info:
        start_iso = time_info.get('start_time', '')
    if not end_iso and time_info:
        end_iso = time_info.get('end_time', '')
    
    # Also check result level
    if not start_iso:
        start_iso = result.get('time_start', '') or result.get('start_time', '')
    if not end_iso:
        end_iso = result.get('time_end', '') or result.get('end_time', '')
    
    # Format time as DD-Mon-YYYY HH:MM (no seconds, no IST)
    readable_start = 'N/A'
    readable_end = 'N/A'
    try:
        if start_iso and start_iso != 'N/A':
            # Handle various ISO formats
            start_clean = start_iso.replace('Z', '+00:00').split('.')[0]  # Remove microseconds
            if 'T' in start_clean:
                dt = datetime.fromisoformat(start_clean)
            else:
                dt = datetime.strptime(start_clean, '%Y-%m-%d %H:%M:%S')
            readable_start = dt.strftime('%d-%b-%Y %H:%M')
        if end_iso and end_iso != 'N/A':
            end_clean = end_iso.replace('Z', '+00:00').split('.')[0]  # Remove microseconds
            if 'T' in end_clean:
                dt = datetime.fromisoformat(end_clean)
            else:
                dt = datetime.strptime(end_clean, '%Y-%m-%d %H:%M:%S')
            readable_end = dt.strftime('%d-%b-%Y %H:%M')
    except Exception as e:
        logging.warning(f"Time parsing error: {e}")
    
    # ✅ ALWAYS generate detailed COP-based efficiency note with explicit ranges
    # Ignore any pre-existing efficiency_note from the API - we want our detailed version
    cop_float = metrics.get('cop', 0) or 0
    
    # Generate detailed note based on COP value with explicit range info
    if cop_float >= 4.5:
        efficiency_note = f"Note: COP of {cop_float:.2f} indicates excellent chiller performance (optimal range: 4.5+). Continue current maintenance schedule."
    elif cop_float >= 3.5:
        efficiency_note = f"Note: COP of {cop_float:.2f} is within acceptable range (normal: 3.5-4.5, optimal: 4.5+). No immediate action required."
    elif cop_float >= 2.5:
        efficiency_note = f"Note: COP of {cop_float:.2f} is below normal range (normal: 3.5-4.5). Consider checking refrigerant levels and cleaning condenser coils."
    elif cop_float >= 1.5:
        efficiency_note = f"Note: COP of {cop_float:.2f} indicates potential issues (normal: 3.5-4.5). Recommend inspection of compressor, refrigerant charge, and heat exchangers."
    elif cop_float > 0:
        efficiency_note = f"Note: COP of {cop_float:.2f} is critically low (normal: 3.5-4.5). Immediate maintenance required - check for refrigerant leaks, compressor issues, or blocked coils."
    else:
        efficiency_note = "Note: Unable to calculate efficiency. Check if chiller is running and sensors are functioning properly."
    
    # Format response - exact same format as chatbot.py
    response = f"""[METRICS_START]
{device_name} Performance:

Start Time: {readable_start}
End Time: {readable_end}

Cooling Efficiency (COP): {cop_value}
Energy Efficiency (EER): {eer_value}
Cooling Load: {cooling_capacity} TR
Power Taken (avg): {avg_power} kW
Power Consumed: {energy_consumed} kWh
Power Cost: {energy_cost}
Run Time: {run_time} hrs

{efficiency_note}
[METRICS_END]"""
    
    return response


# ==================== DASHBOARD/CHART GENERATION ====================

def generate_status_dashboard(
    status_data: List[Dict],
    time_info: Dict[str, Any],
    chart_type: str = "bar",
    chart_focus: str = "all"
) -> Dict[str, Any]:
    """
    Generate dashboard chart using ECharts (rendered to PNG).
    Supports multiple chart types: bar, pie, donut, gauge, combined.
    
    Args:
        status_data: List of device status data from execute_status_query
        time_info: Time range information
        chart_type: "bar" (default), "pie", "donut", "gauge", "combined", "auto"
        chart_focus: "duration", "power", "cost", "all"
    
    Returns:
        Dict with chart_bytes (PNG), success status
    """
    import base64
    
    logging.info(f"\n{'='*80}")
    logging.info(f"GENERATING ECHARTS DASHBOARD")
    logging.info(f"Chart Type: {chart_type}, Focus: {chart_focus}")
    logging.info(f"{'='*80}")
    logging.info(f"Devices: {len(status_data)}")
    
    # Format time range first (needed for no-data message)
    start_str, end_str = _format_time_range(time_info)
    
    # Filter valid data
    valid_data = [d for d in status_data if not d.get('no_data') and not d.get('error')]
    
    if not valid_data:
        # Return proper no-data message with time range
        no_data_msg = "No data available for the selected time period.\n\n"
        no_data_msg += f"Time range: {start_str} to {end_str}"
        return {
            'success': False,
            'no_data': True,
            'message': no_data_msg,
            'time_info': time_info
        }
    
    # Prepare data
    device_names = [d['device_name'] for d in valid_data]
    on_minutes = [d['on_minutes'] for d in valid_data]
    off_minutes = [d['off_minutes'] for d in valid_data]
    on_hours = [round(d['on_minutes'] / 60, 2) for d in valid_data]
    off_hours = [round(d['off_minutes'] / 60, 2) for d in valid_data]
    power_kwh = [round(d.get('power_consumed_kwh', 0), 2) for d in valid_data]
    power_cost = [round(d.get('power_cost', 0), 2) for d in valid_data]
    
    # Determine chart type if auto - default to bar
    if chart_type == "auto":
        chart_type = "bar"
    
    # Generate chart using ECharts
    try:
        chart_bytes = _generate_echarts_dashboard(
            device_names=device_names,
            on_hours=on_hours,
            off_hours=off_hours,
            on_minutes=on_minutes,
            off_minutes=off_minutes,
            power_kwh=power_kwh,
            power_cost=power_cost,
            start_str=start_str,
            end_str=end_str,
            chart_type=chart_type,
            chart_focus=chart_focus
        )
        
        if chart_bytes:
            logging.info(f"Dashboard generated: {len(chart_bytes)} bytes")
            
            # Create summary
            summary = _create_dashboard_summary(valid_data, start_str, end_str)
            
            return {
                'success': True,
                'chart_bytes': chart_bytes,
                'chart_base64': base64.b64encode(chart_bytes).decode('utf-8'),
                'summary': summary,
                'total_power_kwh': sum(power_kwh),
                'total_cost': sum(power_cost),
                'device_count': len(valid_data)
            }
        else:
            return {
                'success': False,
                'message': 'ECharts rendering failed. Check if Chrome/Chromium is installed.'
            }
            
    except ImportError as e:
        logging.error(f"ECharts dependencies not installed: {e}")
        return {
            'success': False,
            'message': f'Selenium not installed. Run: pip install selenium'
        }
    except Exception as e:
        logging.error(f"Dashboard generation failed: {e}")
        import traceback
        traceback.print_exc()
        return {
            'success': False,
            'message': f'Dashboard generation failed: {str(e)}'
        }


def _format_time_range(time_info: Dict) -> tuple:
    """Format time range for display."""
    start_str = time_info.get('start_time', 'N/A')[:16].replace('T', ' ')
    end_str = time_info.get('end_time', 'N/A')[:16].replace('T', ' ')
    
    try:
        start_dt = datetime.fromisoformat(time_info.get('start_time', '').split('.')[0])
        end_dt = datetime.fromisoformat(time_info.get('end_time', '').split('.')[0])
        start_str = start_dt.strftime('%d-%b-%Y %H:%M')
        end_str = end_dt.strftime('%d-%b-%Y %H:%M')
    except:
        pass
    
    return start_str, end_str


def _create_dashboard_summary(valid_data: List[Dict], start_str: str, end_str: str) -> str:
    """Create text summary for dashboard."""
    summary_lines = []
    for d in valid_data:
        name = d['device_name']
        on_dur = format_duration_smart(d['on_minutes'])
        off_dur = format_duration_smart(d['off_minutes'])
        pwr = d.get('power_consumed_kwh', 0)
        cost = d.get('power_cost', 0)
        summary_lines.append(f"{name}:\nON: {on_dur}, OFF: {off_dur}\nPower: {pwr:.3f} kWh, Cost: Rs.{cost:.2f}")
    
    summary = "\n\n".join(summary_lines)
    summary += f"\n\nTime range: {start_str} to {end_str}"
    return summary


def _generate_echarts_dashboard(
    device_names: List[str],
    on_hours: List[float],
    off_hours: List[float],
    on_minutes: List[int],
    off_minutes: List[int],
    power_kwh: List[float],
    power_cost: List[float],
    start_str: str,
    end_str: str,
    chart_type: str = "combined",
    chart_focus: str = "all"
) -> bytes:
    """
    Generate ECharts dashboard with multiple chart types.
    
    Chart Types:
        - combined: 3 charts (bar + pie + gauge) - DEFAULT
        - bar: Bar charts only
        - pie: Pie charts
        - donut: Donut charts  
        - gauge: Gauge charts
        
    Chart Focus:
        - all: Show duration, power, and cost
        - duration: Focus on ON/OFF time
        - power: Focus on power consumption
        - cost: Focus on power cost
    """
    import tempfile
    import os
    import json
    
    logging.info(f"Generating ECharts: type={chart_type}, focus={chart_focus}")
    
    # Calculate totals for pie/donut charts
    total_on = sum(on_hours)
    total_off = sum(off_hours)
    total_power = sum(power_kwh)
    total_cost = sum(power_cost)
    
    # Color palette - vibrant and professional
    COLORS = {
        'chiller1': '#3498db',  # Blue
        'chiller2': '#e74c3c',  # Red
        'chiller3': '#2ecc71',  # Green
        'chiller4': '#9b59b6',  # Purple
        'chiller5': '#f39c12',  # Orange
        'on': '#27ae60',        # Green for ON
        'off': '#c0392b',       # Red for OFF
        'power': '#2980b9',     # Blue for Power
        'cost': '#d35400',      # Orange for Cost
        'gradient_green': ['#a8e6cf', '#27ae60'],
        'gradient_red': ['#ffb3b3', '#c0392b'],
        'gradient_blue': ['#a8d8ff', '#2980b9'],
        'gradient_orange': ['#ffd9b3', '#d35400']
    }
    
    # Device colors
    device_colors = ['#3498db', '#e74c3c', '#2ecc71', '#9b59b6', '#f39c12', '#1abc9c', '#e67e22', '#34495e']
    
    # Generate HTML based on chart type
    if chart_type == "pie":
        html_content = _generate_pie_dashboard(device_names, on_hours, off_hours, power_kwh, power_cost, 
                                                start_str, end_str, chart_focus, device_colors, COLORS)
    elif chart_type == "donut":
        html_content = _generate_donut_dashboard(device_names, on_hours, off_hours, power_kwh, power_cost,
                                                  start_str, end_str, chart_focus, device_colors, COLORS)
    elif chart_type == "gauge":
        html_content = _generate_gauge_dashboard(device_names, on_minutes, off_minutes, power_kwh, power_cost,
                                                  start_str, end_str, chart_focus, COLORS)
    elif chart_type == "bar":
        html_content = _generate_bar_dashboard(device_names, on_hours, off_hours, power_kwh, power_cost,
                                                start_str, end_str, chart_focus, COLORS)
    else:  # combined (default)
        html_content = _generate_combined_dashboard(device_names, on_hours, off_hours, on_minutes, off_minutes,
                                                     power_kwh, power_cost, start_str, end_str, device_colors, COLORS)
    
    # Save HTML to temp file
    with tempfile.NamedTemporaryFile(mode='w', suffix='.html', delete=False, encoding='utf-8') as f:
        f.write(html_content)
        html_path = f.name
    
    try:
        logging.info(f"Rendering HTML to PNG: {html_path}")
        chart_bytes = _render_html_to_png_selenium(html_path)
        logging.info(f"PNG generated: {len(chart_bytes)} bytes")
        os.unlink(html_path)
        return chart_bytes
    except Exception as e:
        logging.error(f"Selenium rendering failed: {e}")
        if os.path.exists(html_path):
            os.unlink(html_path)
        raise


def _get_dashboard_css() -> str:
    """Common CSS for all dashboard types - clean white background."""
    return '''
        * { margin: 0; padding: 0; box-sizing: border-box; }
        body {
            background: #ffffff;
            font-family: 'Segoe UI', 'Roboto', Arial, sans-serif;
            padding: 20px;
        }
        .dashboard {
            background: #ffffff;
            padding: 20px;
        }
        .header {
            text-align: center;
            margin-bottom: 20px;
            padding-bottom: 15px;
            border-bottom: 2px solid #e0e0e0;
        }
        .header h1 {
            font-size: 24px;
            font-weight: 600;
            color: #1565c0;
            margin-bottom: 6px;
        }
        .header .subtitle {
            font-size: 13px;
            color: #666666;
        }
        .charts-row {
            display: flex;
            justify-content: space-between;
            gap: 15px;
            flex-wrap: wrap;
        }
        .chart-card {
            flex: 1;
            min-width: 300px;
            background: #fafafa;
            border-radius: 12px;
            padding: 15px;
            box-shadow: 0 2px 8px rgba(0,0,0,0.08);
            border: 1px solid #eeeeee;
        }
        .chart-title {
            text-align: center;
            font-size: 15px;
            font-weight: 600;
            color: #333333;
            margin-bottom: 8px;
        }
        .chart-box {
            width: 100%;
            height: 320px;
        }
        .stats-row {
            display: flex;
            justify-content: center;
            gap: 25px;
            margin-top: 15px;
            padding-top: 15px;
            border-top: 1px solid #eeeeee;
        }
        .stat-item {
            text-align: center;
            padding: 10px 20px;
            background: #f5f5f5;
            border-radius: 8px;
        }
        .stat-value {
            font-size: 20px;
            font-weight: 700;
            color: #1565c0;
        }
        .stat-label {
            font-size: 11px;
            color: #666666;
            margin-top: 3px;
            text-transform: uppercase;
        }
    '''


def _generate_combined_dashboard(device_names, on_hours, off_hours, on_minutes, off_minutes,
                                  power_kwh, power_cost, start_str, end_str, device_colors, COLORS) -> str:
    """Generate combined dashboard with bar, donut, and gauge charts."""
    import json
    
    total_power = sum(power_kwh)
    total_cost = sum(power_cost)
    
    # Prepare pie data for power distribution
    power_pie_data = [{"value": p, "name": n} for n, p in zip(device_names, power_kwh) if p > 0]
    
    # Calculate efficiency (ON time percentage)
    efficiencies = []
    for on, off in zip(on_minutes, off_minutes):
        total = on + off
        eff = round((on / total * 100), 1) if total > 0 else 0
        efficiencies.append(eff)
    
    return f'''<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <script src="https://cdn.jsdelivr.net/npm/echarts@5.4.3/dist/echarts.min.js"></script>
    <style>{_get_dashboard_css()}</style>
</head>
<body>
    <div class="dashboard">
        <div class="header">
            <h1>Chiller Performance Dashboard</h1>
            <div class="subtitle">{start_str} to {end_str}</div>
        </div>
        <div class="charts-row">
            <div class="chart-card">
                <div class="chart-title">ON/OFF Duration (Hours)</div>
                <div class="chart-box" id="chart1"></div>
            </div>
            <div class="chart-card">
                <div class="chart-title">Power Distribution</div>
                <div class="chart-box" id="chart2"></div>
            </div>
            <div class="chart-card">
                <div class="chart-title">Utilization Rate</div>
                <div class="chart-box" id="chart3"></div>
            </div>
        </div>
        <div class="stats-row">
            <div class="stat-item">
                <div class="stat-value">{total_power:,.1f}</div>
                <div class="stat-label">Total kWh</div>
            </div>
            <div class="stat-item">
                <div class="stat-value">Rs.{total_cost:,.0f}</div>
                <div class="stat-label">Total Cost</div>
            </div>
            <div class="stat-item">
                <div class="stat-value">{len(device_names)}</div>
                <div class="stat-label">Chillers</div>
            </div>
        </div>
    </div>
    <script>
        // Chart 1: Stacked Bar Chart
        var chart1 = echarts.init(document.getElementById('chart1'));
        chart1.setOption({{
            tooltip: {{
                trigger: 'axis',
                axisPointer: {{ type: 'shadow' }},
                backgroundColor: 'rgba(50,50,50,0.9)',
                borderColor: '#667eea',
                textStyle: {{ color: '#fff' }}
            }},
            legend: {{
                data: ['ON Time', 'OFF Time'],
                bottom: 0,
                textStyle: {{ fontSize: 11 }}
            }},
            grid: {{
                left: '8%', right: '5%', bottom: '18%', top: '8%'
            }},
            xAxis: {{
                type: 'category',
                data: {json.dumps(device_names)},
                axisLabel: {{ fontSize: 11, color: '#555' }},
                axisLine: {{ lineStyle: {{ color: '#ddd' }} }}
            }},
            yAxis: {{
                type: 'value',
                name: 'Hours',
                nameTextStyle: {{ fontSize: 11, color: '#888' }},
                axisLabel: {{ fontSize: 10, color: '#888' }},
                splitLine: {{ lineStyle: {{ color: '#f0f0f0' }} }}
            }},
            series: [
                {{
                    name: 'ON Time',
                    type: 'bar',
                    stack: 'total',
                    data: {json.dumps(on_hours)},
                    itemStyle: {{
                        color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
                            {{ offset: 0, color: '#69f0ae' }},
                            {{ offset: 1, color: '#00c853' }}
                        ]),
                        borderRadius: [0, 0, 0, 0]
                    }},
                    label: {{ show: true, position: 'inside', fontSize: 10, color: '#fff', formatter: '{{c}}h' }}
                }},
                {{
                    name: 'OFF Time',
                    type: 'bar',
                    stack: 'total',
                    data: {json.dumps(off_hours)},
                    itemStyle: {{
                        color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
                            {{ offset: 0, color: '#ff8a80' }},
                            {{ offset: 1, color: '#ff5252' }}
                        ]),
                        borderRadius: [4, 4, 0, 0]
                    }},
                    label: {{ show: true, position: 'inside', fontSize: 10, color: '#fff', formatter: '{{c}}h' }}
                }}
            ]
        }});

        // Chart 2: Donut Chart for Power Distribution
        var chart2 = echarts.init(document.getElementById('chart2'));
        chart2.setOption({{
            tooltip: {{
                trigger: 'item',
                formatter: '{{b}}<br/>{{c}} kWh ({{d}}%)',
                backgroundColor: 'rgba(50,50,50,0.9)',
                borderColor: '#667eea',
                textStyle: {{ color: '#fff' }}
            }},
            legend: {{
                orient: 'horizontal',
                bottom: 0,
                textStyle: {{ fontSize: 10 }}
            }},
            series: [{{
                name: 'Power',
                type: 'pie',
                radius: ['45%', '70%'],
                center: ['50%', '45%'],
                avoidLabelOverlap: true,
                itemStyle: {{
                    borderRadius: 8,
                    borderColor: '#fff',
                    borderWidth: 3
                }},
                label: {{
                    show: true,
                    position: 'outside',
                    formatter: '{{b}}\\n{{d}}%',
                    fontSize: 11
                }},
                labelLine: {{
                    show: true,
                    length: 10,
                    length2: 15
                }},
                emphasis: {{
                    label: {{ show: true, fontSize: 14, fontWeight: 'bold' }},
                    itemStyle: {{ shadowBlur: 20, shadowColor: 'rgba(0,0,0,0.3)' }}
                }},
                data: {json.dumps(power_pie_data)},
                color: {json.dumps(device_colors[:len(device_names)])}
            }}]
        }});

        // Chart 3: Gauge Chart for Utilization
        var chart3 = echarts.init(document.getElementById('chart3'));
        var avgEfficiency = {round(sum(efficiencies)/len(efficiencies), 1) if efficiencies else 0};
        chart3.setOption({{
            series: [{{
                type: 'gauge',
                startAngle: 200,
                endAngle: -20,
                min: 0,
                max: 100,
                splitNumber: 10,
                center: ['50%', '55%'],
                radius: '85%',
                itemStyle: {{
                    color: new echarts.graphic.LinearGradient(0, 0, 1, 0, [
                        {{ offset: 0, color: '#ff6b6b' }},
                        {{ offset: 0.5, color: '#feca57' }},
                        {{ offset: 1, color: '#1dd1a1' }}
                    ])
                }},
                progress: {{
                    show: true,
                    width: 25,
                    roundCap: true
                }},
                pointer: {{
                    show: true,
                    length: '60%',
                    width: 6,
                    itemStyle: {{ color: '#667eea' }}
                }},
                axisLine: {{
                    lineStyle: {{ width: 25, color: [[1, '#f0f0f0']] }}
                }},
                axisTick: {{
                    distance: -35,
                    splitNumber: 5,
                    lineStyle: {{ width: 2, color: '#999' }}
                }},
                splitLine: {{
                    distance: -42,
                    length: 14,
                    lineStyle: {{ width: 3, color: '#999' }}
                }},
                axisLabel: {{
                    distance: -20,
                    color: '#666',
                    fontSize: 10
                }},
                anchor: {{
                    show: true,
                    size: 20,
                    itemStyle: {{ borderColor: '#667eea', borderWidth: 3 }}
                }},
                title: {{
                    show: true,
                    offsetCenter: [0, '85%'],
                    fontSize: 14,
                    color: '#666'
                }},
                detail: {{
                    valueAnimation: true,
                    width: '60%',
                    lineHeight: 40,
                    borderRadius: 8,
                    offsetCenter: [0, '40%'],
                    fontSize: 28,
                    fontWeight: 'bold',
                    formatter: '{{value}}%',
                    color: '#667eea'
                }},
                data: [{{ value: avgEfficiency, name: 'Avg Utilization' }}]
            }}]
        }});
    </script>
</body>
</html>'''


def _generate_pie_dashboard(device_names, on_hours, off_hours, power_kwh, power_cost,
                             start_str, end_str, chart_focus, device_colors, COLORS) -> str:
    """Generate pie chart dashboard."""
    import json
    
    total_power = sum(power_kwh)
    total_cost = sum(power_cost)
    total_on = sum(on_hours)
    total_off = sum(off_hours)
    
    # Prepare data
    power_data = [{"value": round(p, 2), "name": n} for n, p in zip(device_names, power_kwh) if p > 0]
    cost_data = [{"value": round(c, 2), "name": n} for n, c in zip(device_names, power_cost) if c > 0]
    duration_data = [{"value": round(h, 2), "name": n} for n, h in zip(device_names, on_hours)]
    
    return f'''<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <script src="https://cdn.jsdelivr.net/npm/echarts@5.4.3/dist/echarts.min.js"></script>
    <style>{_get_dashboard_css()}</style>
</head>
<body>
    <div class="dashboard">
        <div class="header">
            <h1>Chiller Analysis - Pie Charts</h1>
            <div class="subtitle">{start_str} to {end_str}</div>
        </div>
        <div class="charts-row">
            <div class="chart-card">
                <div class="chart-title">Running Time Distribution</div>
                <div class="chart-box" id="chart1"></div>
            </div>
            <div class="chart-card">
                <div class="chart-title">Power Consumption Share</div>
                <div class="chart-box" id="chart2"></div>
            </div>
            <div class="chart-card">
                <div class="chart-title">Cost Distribution</div>
                <div class="chart-box" id="chart3"></div>
            </div>
        </div>
        <div class="stats-row">
            <div class="stat-item">
                <div class="stat-value">{total_on:,.1f}h</div>
                <div class="stat-label">Total ON Time</div>
            </div>
            <div class="stat-item">
                <div class="stat-value">{total_power:,.1f}</div>
                <div class="stat-label">Total kWh</div>
            </div>
            <div class="stat-item">
                <div class="stat-value">Rs.{total_cost:,.0f}</div>
                <div class="stat-label">Total Cost</div>
            </div>
        </div>
    </div>
    <script>
        var colors = {json.dumps(device_colors[:len(device_names)])};
        
        // Pie Chart 1: Duration
        var chart1 = echarts.init(document.getElementById('chart1'));
        chart1.setOption({{
            tooltip: {{
                trigger: 'item',
                formatter: '{{b}}<br/>{{c}} hours ({{d}}%)',
                backgroundColor: 'rgba(50,50,50,0.9)',
                textStyle: {{ color: '#fff' }}
            }},
            legend: {{ bottom: 0, textStyle: {{ fontSize: 10 }} }},
            series: [{{
                type: 'pie',
                radius: ['0%', '65%'],
                center: ['50%', '45%'],
                roseType: 'radius',
                itemStyle: {{
                    borderRadius: 5,
                    borderColor: '#fff',
                    borderWidth: 2
                }},
                label: {{
                    show: true,
                    formatter: '{{b}}\\n{{d}}%',
                    fontSize: 11
                }},
                emphasis: {{
                    itemStyle: {{ shadowBlur: 20, shadowColor: 'rgba(0,0,0,0.3)' }}
                }},
                data: {json.dumps(duration_data)},
                color: colors
            }}]
        }});

        // Pie Chart 2: Power
        var chart2 = echarts.init(document.getElementById('chart2'));
        chart2.setOption({{
            tooltip: {{
                trigger: 'item',
                formatter: '{{b}}<br/>{{c}} kWh ({{d}}%)',
                backgroundColor: 'rgba(50,50,50,0.9)',
                textStyle: {{ color: '#fff' }}
            }},
            legend: {{ bottom: 0, textStyle: {{ fontSize: 10 }} }},
            series: [{{
                type: 'pie',
                radius: ['0%', '65%'],
                center: ['50%', '45%'],
                roseType: 'area',
                itemStyle: {{
                    borderRadius: 5,
                    borderColor: '#fff',
                    borderWidth: 2
                }},
                label: {{
                    show: true,
                    formatter: '{{b}}\\n{{d}}%',
                    fontSize: 11
                }},
                emphasis: {{
                    itemStyle: {{ shadowBlur: 20, shadowColor: 'rgba(0,0,0,0.3)' }}
                }},
                data: {json.dumps(power_data)},
                color: colors
            }}]
        }});

        // Pie Chart 3: Cost
        var chart3 = echarts.init(document.getElementById('chart3'));
        chart3.setOption({{
            tooltip: {{
                trigger: 'item',
                formatter: '{{b}}<br/>Rs.{{c}} ({{d}}%)',
                backgroundColor: 'rgba(50,50,50,0.9)',
                textStyle: {{ color: '#fff' }}
            }},
            legend: {{ bottom: 0, textStyle: {{ fontSize: 10 }} }},
            series: [{{
                type: 'pie',
                radius: ['0%', '65%'],
                center: ['50%', '45%'],
                itemStyle: {{
                    borderRadius: 8,
                    borderColor: '#fff',
                    borderWidth: 3
                }},
                label: {{
                    show: true,
                    formatter: '{{b}}\\n{{d}}%',
                    fontSize: 11
                }},
                emphasis: {{
                    itemStyle: {{ shadowBlur: 20, shadowColor: 'rgba(0,0,0,0.3)' }}
                }},
                data: {json.dumps(cost_data)},
                color: colors
            }}]
        }});
    </script>
</body>
</html>'''


def _generate_donut_dashboard(device_names, on_hours, off_hours, power_kwh, power_cost,
                               start_str, end_str, chart_focus, device_colors, COLORS) -> str:
    """Generate donut chart dashboard."""
    import json
    
    total_power = sum(power_kwh)
    total_cost = sum(power_cost)
    total_on = sum(on_hours)
    total_off = sum(off_hours)
    
    power_data = [{"value": round(p, 2), "name": n} for n, p in zip(device_names, power_kwh) if p > 0]
    cost_data = [{"value": round(c, 2), "name": n} for n, c in zip(device_names, power_cost) if c > 0]
    on_off_data = [
        {"value": round(total_on, 2), "name": "ON Time"},
        {"value": round(total_off, 2), "name": "OFF Time"}
    ]
    
    return f'''<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <script src="https://cdn.jsdelivr.net/npm/echarts@5.4.3/dist/echarts.min.js"></script>
    <style>{_get_dashboard_css()}</style>
</head>
<body>
    <div class="dashboard">
        <div class="header">
            <h1>Chiller Analysis - Donut Charts</h1>
            <div class="subtitle">{start_str} to {end_str}</div>
        </div>
        <div class="charts-row">
            <div class="chart-card">
                <div class="chart-title">Total ON vs OFF Time</div>
                <div class="chart-box" id="chart1"></div>
            </div>
            <div class="chart-card">
                <div class="chart-title">Power by Chiller</div>
                <div class="chart-box" id="chart2"></div>
            </div>
            <div class="chart-card">
                <div class="chart-title">Cost by Chiller</div>
                <div class="chart-box" id="chart3"></div>
            </div>
        </div>
        <div class="stats-row">
            <div class="stat-item">
                <div class="stat-value">{total_on:,.1f}h</div>
                <div class="stat-label">Total ON</div>
            </div>
            <div class="stat-item">
                <div class="stat-value">{total_off:,.1f}h</div>
                <div class="stat-label">Total OFF</div>
            </div>
            <div class="stat-item">
                <div class="stat-value">{total_power:,.1f}</div>
                <div class="stat-label">Total kWh</div>
            </div>
            <div class="stat-item">
                <div class="stat-value">Rs.{total_cost:,.0f}</div>
                <div class="stat-label">Total Cost</div>
            </div>
        </div>
    </div>
    <script>
        var deviceColors = {json.dumps(device_colors[:len(device_names)])};
        
        // Donut 1: ON/OFF
        var chart1 = echarts.init(document.getElementById('chart1'));
        chart1.setOption({{
            tooltip: {{
                trigger: 'item',
                formatter: '{{b}}<br/>{{c}} hours ({{d}}%)',
                backgroundColor: 'rgba(50,50,50,0.9)',
                textStyle: {{ color: '#fff' }}
            }},
            legend: {{ bottom: 0, textStyle: {{ fontSize: 11 }} }},
            graphic: [{{
                type: 'text',
                left: 'center',
                top: '42%',
                style: {{
                    text: '{total_on + total_off:.1f}h',
                    fontSize: 22,
                    fontWeight: 'bold',
                    fill: '#333'
                }}
            }}, {{
                type: 'text',
                left: 'center',
                top: '52%',
                style: {{
                    text: 'Total Hours',
                    fontSize: 11,
                    fill: '#888'
                }}
            }}],
            series: [{{
                type: 'pie',
                radius: ['50%', '75%'],
                center: ['50%', '48%'],
                avoidLabelOverlap: true,
                itemStyle: {{
                    borderRadius: 10,
                    borderColor: '#fff',
                    borderWidth: 4
                }},
                label: {{
                    show: true,
                    position: 'outside',
                    formatter: '{{b}}\\n{{c}}h',
                    fontSize: 11
                }},
                emphasis: {{
                    itemStyle: {{ shadowBlur: 20, shadowColor: 'rgba(0,0,0,0.3)' }}
                }},
                data: {json.dumps(on_off_data)},
                color: ['#00c853', '#ff5252']
            }}]
        }});

        // Donut 2: Power
        var chart2 = echarts.init(document.getElementById('chart2'));
        chart2.setOption({{
            tooltip: {{
                trigger: 'item',
                formatter: '{{b}}<br/>{{c}} kWh ({{d}}%)',
                backgroundColor: 'rgba(50,50,50,0.9)',
                textStyle: {{ color: '#fff' }}
            }},
            legend: {{ bottom: 0, textStyle: {{ fontSize: 10 }} }},
            graphic: [{{
                type: 'text',
                left: 'center',
                top: '42%',
                style: {{
                    text: '{total_power:,.0f}',
                    fontSize: 22,
                    fontWeight: 'bold',
                    fill: '#333'
                }}
            }}, {{
                type: 'text',
                left: 'center',
                top: '52%',
                style: {{
                    text: 'kWh',
                    fontSize: 11,
                    fill: '#888'
                }}
            }}],
            series: [{{
                type: 'pie',
                radius: ['50%', '75%'],
                center: ['50%', '48%'],
                itemStyle: {{
                    borderRadius: 10,
                    borderColor: '#fff',
                    borderWidth: 4
                }},
                label: {{
                    show: true,
                    position: 'outside',
                    formatter: '{{b}}\\n{{d}}%',
                    fontSize: 10
                }},
                emphasis: {{
                    itemStyle: {{ shadowBlur: 20, shadowColor: 'rgba(0,0,0,0.3)' }}
                }},
                data: {json.dumps(power_data)},
                color: deviceColors
            }}]
        }});

        // Donut 3: Cost
        var chart3 = echarts.init(document.getElementById('chart3'));
        chart3.setOption({{
            tooltip: {{
                trigger: 'item',
                formatter: '{{b}}<br/>Rs.{{c}} ({{d}}%)',
                backgroundColor: 'rgba(50,50,50,0.9)',
                textStyle: {{ color: '#fff' }}
            }},
            legend: {{ bottom: 0, textStyle: {{ fontSize: 10 }} }},
            graphic: [{{
                type: 'text',
                left: 'center',
                top: '42%',
                style: {{
                    text: 'Rs.{total_cost:,.0f}',
                    fontSize: 20,
                    fontWeight: 'bold',
                    fill: '#333'
                }}
            }}, {{
                type: 'text',
                left: 'center',
                top: '52%',
                style: {{
                    text: 'Total Cost',
                    fontSize: 11,
                    fill: '#888'
                }}
            }}],
            series: [{{
                type: 'pie',
                radius: ['50%', '75%'],
                center: ['50%', '48%'],
                itemStyle: {{
                    borderRadius: 10,
                    borderColor: '#fff',
                    borderWidth: 4
                }},
                label: {{
                    show: true,
                    position: 'outside',
                    formatter: '{{b}}\\n{{d}}%',
                    fontSize: 10
                }},
                emphasis: {{
                    itemStyle: {{ shadowBlur: 20, shadowColor: 'rgba(0,0,0,0.3)' }}
                }},
                data: {json.dumps(cost_data)},
                color: deviceColors
            }}]
        }});
    </script>
</body>
</html>'''


def _generate_gauge_dashboard(device_names, on_minutes, off_minutes, power_kwh, power_cost,
                               start_str, end_str, chart_focus, COLORS) -> str:
    """Generate gauge chart dashboard showing utilization rates."""
    import json
    
    # Calculate utilization percentages
    gauges_data = []
    for i, (name, on, off) in enumerate(zip(device_names, on_minutes, off_minutes)):
        total = on + off
        utilization = round((on / total * 100), 1) if total > 0 else 0
        gauges_data.append({
            "name": name,
            "value": utilization,
            "power": power_kwh[i],
            "cost": power_cost[i]
        })
    
    total_power = sum(power_kwh)
    total_cost = sum(power_cost)
    avg_util = round(sum(g['value'] for g in gauges_data) / len(gauges_data), 1) if gauges_data else 0
    
    # Generate gauge charts for each device
    gauge_charts_js = ""
    for i, g in enumerate(gauges_data):
        gauge_charts_js += f'''
        var gauge{i+1} = echarts.init(document.getElementById('gauge{i+1}'));
        gauge{i+1}.setOption({{
            series: [{{
                type: 'gauge',
                startAngle: 200,
                endAngle: -20,
                min: 0,
                max: 100,
                center: ['50%', '60%'],
                radius: '90%',
                itemStyle: {{
                    color: new echarts.graphic.LinearGradient(0, 0, 1, 0, [
                        {{ offset: 0, color: '#ff6b6b' }},
                        {{ offset: 0.5, color: '#feca57' }},
                        {{ offset: 1, color: '#1dd1a1' }}
                    ])
                }},
                progress: {{ show: true, width: 20, roundCap: true }},
                pointer: {{ show: true, length: '50%', width: 5, itemStyle: {{ color: '#667eea' }} }},
                axisLine: {{ lineStyle: {{ width: 20, color: [[1, '#f0f0f0']] }} }},
                axisTick: {{ show: false }},
                splitLine: {{ distance: -25, length: 10, lineStyle: {{ width: 2, color: '#bbb' }} }},
                axisLabel: {{ distance: -15, color: '#888', fontSize: 9 }},
                anchor: {{ show: true, size: 15, itemStyle: {{ borderColor: '#667eea', borderWidth: 2 }} }},
                title: {{ show: false }},
                detail: {{
                    valueAnimation: true,
                    offsetCenter: [0, '30%'],
                    fontSize: 24,
                    fontWeight: 'bold',
                    formatter: '{{value}}%',
                    color: '#333'
                }},
                data: [{{ value: {g['value']} }}]
            }}]
        }});
        '''
    
    # Generate HTML for gauge containers
    gauge_html = ""
    for i, g in enumerate(gauges_data):
        gauge_html += f'''
            <div class="chart-card" style="min-width: 250px;">
                <div class="chart-title">{g['name']}</div>
                <div class="chart-box" id="gauge{i+1}" style="height: 280px;"></div>
                <div style="text-align: center; margin-top: -10px;">
                    <span style="color: #2980b9; font-weight: 600;">{g['power']:.1f} kWh</span>
                    <span style="margin: 0 10px; color: #ccc;">|</span>
                    <span style="color: #d35400; font-weight: 600;">Rs.{g['cost']:.0f}</span>
                </div>
            </div>
        '''
    
    return f'''<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <script src="https://cdn.jsdelivr.net/npm/echarts@5.4.3/dist/echarts.min.js"></script>
    <style>{_get_dashboard_css()}</style>
</head>
<body>
    <div class="dashboard">
        <div class="header">
            <h1>Chiller Utilization Dashboard</h1>
            <div class="subtitle">{start_str} to {end_str}</div>
        </div>
        <div class="charts-row">
            {gauge_html}
        </div>
        <div class="stats-row">
            <div class="stat-item">
                <div class="stat-value">{avg_util}%</div>
                <div class="stat-label">Avg Utilization</div>
            </div>
            <div class="stat-item">
                <div class="stat-value">{total_power:,.1f}</div>
                <div class="stat-label">Total kWh</div>
            </div>
            <div class="stat-item">
                <div class="stat-value">Rs.{total_cost:,.0f}</div>
                <div class="stat-label">Total Cost</div>
            </div>
        </div>
    </div>
    <script>
        {gauge_charts_js}
    </script>
</body>
</html>'''


def _generate_bar_dashboard(device_names, on_hours, off_hours, power_kwh, power_cost,
                             start_str, end_str, chart_focus, COLORS) -> str:
    """Generate bar chart dashboard - clean style matching screenshot."""
    import json
    
    total_power = sum(power_kwh)
    total_cost = sum(power_cost)
    total_on = sum(on_hours)
    
    return f'''<!DOCTYPE html>
<html>
<head>
    <meta charset="UTF-8">
    <script src="https://cdn.jsdelivr.net/npm/echarts@5.4.3/dist/echarts.min.js"></script>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{
            background: #ffffff;
            font-family: 'Segoe UI', Arial, sans-serif;
            padding: 15px;
        }}
        .header {{
            text-align: center;
            margin-bottom: 15px;
        }}
        .header h1 {{
            font-size: 22px;
            font-weight: 600;
            color: #1565c0;
            margin-bottom: 4px;
        }}
        .header .subtitle {{
            font-size: 12px;
            color: #666666;
        }}
        .charts-row {{
            display: flex;
            justify-content: space-between;
            gap: 12px;
        }}
        .chart-card {{
            flex: 1;
            background: #fafafa;
            border-radius: 8px;
            padding: 12px;
            box-shadow: 0 1px 4px rgba(0,0,0,0.08);
        }}
        .chart-title {{
            text-align: center;
            font-size: 14px;
            font-weight: 600;
            color: #333333;
            margin-bottom: 5px;
        }}
        .chart-box {{
            width: 100%;
            height: 300px;
        }}
    </style>
</head>
<body>
    <div class="header">
        <h1>Chiller Status Dashboard</h1>
        <div class="subtitle">{start_str} to {end_str}</div>
    </div>
    <div class="charts-row">
        <div class="chart-card">
            <div class="chart-title">ON/OFF Duration</div>
            <div class="chart-box" id="chart1"></div>
        </div>
        <div class="chart-card">
            <div class="chart-title">Power Consumed</div>
            <div class="chart-box" id="chart2"></div>
        </div>
        <div class="chart-card">
            <div class="chart-title">Power Cost</div>
            <div class="chart-box" id="chart3"></div>
        </div>
    </div>
    <script>
        // Chart 1: ON/OFF Duration
        var chart1 = echarts.init(document.getElementById('chart1'));
        chart1.setOption({{
            tooltip: {{
                trigger: 'axis',
                axisPointer: {{ type: 'shadow' }}
            }},
            legend: {{
                bottom: 5,
                data: ['ON Time', 'OFF Time'],
                textStyle: {{ fontSize: 11, color: '#333' }}
            }},
            grid: {{
                left: '8%',
                right: '4%',
                bottom: '18%',
                top: '8%'
            }},
            xAxis: {{
                type: 'category',
                data: {json.dumps(device_names)},
                axisLabel: {{ fontSize: 11, color: '#333' }},
                axisLine: {{ lineStyle: {{ color: '#cccccc' }} }}
            }},
            yAxis: {{
                type: 'value',
                name: 'Hours',
                nameTextStyle: {{ fontSize: 11, color: '#666' }},
                axisLabel: {{ fontSize: 10, color: '#666' }},
                axisLine: {{ lineStyle: {{ color: '#cccccc' }} }},
                splitLine: {{ lineStyle: {{ color: '#eeeeee' }} }}
            }},
            series: [
                {{
                    name: 'ON Time',
                    type: 'bar',
                    data: {json.dumps(on_hours)},
                    itemStyle: {{ color: '#4caf50' }},
                    barWidth: '30%',
                    label: {{
                        show: true,
                        position: 'top',
                        fontSize: 10,
                        color: '#4caf50',
                        formatter: '{{c}}h'
                    }}
                }},
                {{
                    name: 'OFF Time',
                    type: 'bar',
                    data: {json.dumps(off_hours)},
                    itemStyle: {{ color: '#f44336' }},
                    barWidth: '30%',
                    label: {{
                        show: true,
                        position: 'top',
                        fontSize: 10,
                        color: '#f44336',
                        formatter: '{{c}}h'
                    }}
                }}
            ]
        }});

        // Chart 2: Power Consumed
        var chart2 = echarts.init(document.getElementById('chart2'));
        chart2.setOption({{
            tooltip: {{
                trigger: 'axis',
                axisPointer: {{ type: 'shadow' }},
                formatter: '{{b}}<br/>{{c}} kWh'
            }},
            grid: {{
                left: '12%',
                right: '4%',
                bottom: '12%',
                top: '8%'
            }},
            xAxis: {{
                type: 'category',
                data: {json.dumps(device_names)},
                axisLabel: {{ fontSize: 11, color: '#333' }},
                axisLine: {{ lineStyle: {{ color: '#cccccc' }} }}
            }},
            yAxis: {{
                type: 'value',
                name: 'kWh',
                nameTextStyle: {{ fontSize: 11, color: '#666' }},
                axisLabel: {{ fontSize: 10, color: '#666' }},
                axisLine: {{ lineStyle: {{ color: '#cccccc' }} }},
                splitLine: {{ lineStyle: {{ color: '#eeeeee' }} }}
            }},
            series: [{{
                type: 'bar',
                data: {json.dumps(power_kwh)},
                itemStyle: {{ color: '#2196f3' }},
                barWidth: '45%',
                label: {{
                    show: true,
                    position: 'top',
                    fontSize: 10,
                    color: '#2196f3',
                    fontWeight: 'bold'
                }}
            }}]
        }});

        // Chart 3: Power Cost
        var chart3 = echarts.init(document.getElementById('chart3'));
        chart3.setOption({{
            tooltip: {{
                trigger: 'axis',
                axisPointer: {{ type: 'shadow' }},
                formatter: '{{b}}<br/>Rs.{{c}}'
            }},
            grid: {{
                left: '15%',
                right: '4%',
                bottom: '12%',
                top: '8%'
            }},
            xAxis: {{
                type: 'category',
                data: {json.dumps(device_names)},
                axisLabel: {{ fontSize: 11, color: '#333' }},
                axisLine: {{ lineStyle: {{ color: '#cccccc' }} }}
            }},
            yAxis: {{
                type: 'value',
                name: 'Rs.',
                nameTextStyle: {{ fontSize: 11, color: '#666' }},
                axisLabel: {{ fontSize: 10, color: '#666' }},
                axisLine: {{ lineStyle: {{ color: '#cccccc' }} }},
                splitLine: {{ lineStyle: {{ color: '#eeeeee' }} }}
            }},
            series: [{{
                type: 'bar',
                data: {json.dumps(power_cost)},
                itemStyle: {{ color: '#ff9800' }},
                barWidth: '45%',
                label: {{
                    show: true,
                    position: 'top',
                    fontSize: 10,
                    color: '#ff9800',
                    fontWeight: 'bold',
                    formatter: 'Rs.{{c}}'
                }}
            }}]
        }});
    </script>
</body>
</html>'''


def _render_html_to_png_selenium(html_path: str, width: int = 1600, height: int = 500) -> bytes:
    """
    Render HTML file to PNG using headless Chrome/Selenium.
    Works on servers without display (headless mode).
    
    Args:
        html_path: Path to HTML file
        width: Screenshot width
        height: Screenshot height
    
    Returns:
        PNG image bytes
    """
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    import time
    
    # Configure Chrome for headless server operation
    chrome_options = Options()
    chrome_options.add_argument('--headless')  # Run without display
    chrome_options.add_argument('--no-sandbox')  # Required for running as root
    chrome_options.add_argument('--disable-dev-shm-usage')  # Overcome limited resource problems
    chrome_options.add_argument('--disable-gpu')  # Disable GPU acceleration
    chrome_options.add_argument('--disable-extensions')
    chrome_options.add_argument('--disable-infobars')
    chrome_options.add_argument(f'--window-size={width},{height}')
    chrome_options.add_argument('--hide-scrollbars')
    chrome_options.add_argument('--force-device-scale-factor=2')  # High DPI
    
    # Additional options for stability
    chrome_options.add_argument('--disable-software-rasterizer')
    chrome_options.add_argument('--disable-background-networking')
    chrome_options.add_argument('--disable-default-apps')
    chrome_options.add_argument('--disable-sync')
    chrome_options.add_argument('--disable-translate')
    chrome_options.add_argument('--mute-audio')
    chrome_options.add_argument('--no-first-run')
    chrome_options.add_argument('--safebrowsing-disable-auto-update')
    
    driver = None
    try:
        # Create WebDriver
        driver = webdriver.Chrome(options=chrome_options)
        
        # Load the HTML file
        file_url = f'file://{html_path}'
        driver.get(file_url)
        
        # Wait for ECharts to render (check for canvas elements)
        time.sleep(3)  # Give ECharts time to render
        
        # Get page dimensions and resize if needed
        total_width = driver.execute_script("return document.body.scrollWidth")
        total_height = driver.execute_script("return document.body.scrollHeight")
        
        # Set window size to capture full content
        driver.set_window_size(max(width, total_width + 50), max(height, total_height + 50))
        
        # Small delay after resize
        time.sleep(0.5)
        
        # Take screenshot
        png_bytes = driver.get_screenshot_as_png()
        
        return png_bytes
        
    finally:
        if driver:
            driver.quit()


def format_duration_smart(minutes: int) -> str:
    """
    Smart format for duration - shows days, hours, minutes as appropriate.
    Examples: "2d 5h 30m", "5h 30m", "45m", "1w 2d"
    """
    if minutes == 0:
        return "0m"
    
    weeks = minutes // (60 * 24 * 7)
    remaining = minutes % (60 * 24 * 7)
    days = remaining // (60 * 24)
    remaining = remaining % (60 * 24)
    hours = remaining // 60
    mins = remaining % 60
    
    parts = []
    if weeks > 0:
        parts.append(f"{weeks}w")
    if days > 0:
        parts.append(f"{days}d")
    if hours > 0:
        parts.append(f"{hours}h")
    if mins > 0 and weeks == 0:  # Don't show minutes if we have weeks
        parts.append(f"{mins}m")
    
    return " ".join(parts) if parts else "0m"


def format_duration_short(minutes: int) -> str:
    """Short format for duration (e.g., '1h 37m')."""
    if minutes == 0:
        return "0m"
    
    hours = minutes // 60
    mins = minutes % 60
    
    if hours > 0 and mins > 0:
        return f"{hours}h {mins}m"
    elif hours > 0:
        return f"{hours}h"
    else:
        return f"{mins}m"


def execute_dashboard_query(
    devices: List[Dict],
    time_info: Dict[str, Any],
    redis_client=None,
    chart_type: str = "bar",
    chart_focus: str = "all"
) -> Dict[str, Any]:
    """
    Execute status query and generate dashboard chart (PNG only).
    
    Args:
        devices: List of device info
        time_info: Time range info
        redis_client: Redis client for storing chart
        chart_type: "bar" (default), "pie", "donut", "gauge", "combined", "auto"
        chart_focus: "duration", "power", "cost", "all"
    
    Returns dict with chart PNG and text summary.
    """
    logging.info(f"\n{'='*80}")
    logging.info(f"EXECUTING DASHBOARD QUERY")
    logging.info(f"Chart Type: {chart_type}, Focus: {chart_focus}")
    logging.info(f"{'='*80}")
    
    # First, get status data
    status_result = execute_status_query(devices, time_info)
    
    if not status_result.get('success'):
        return status_result
    
    status_data = status_result.get('data', [])
    
    # Generate dashboard chart (PNG) with specified type
    dashboard_result = generate_status_dashboard(
        status_data, 
        time_info,
        chart_type=chart_type,
        chart_focus=chart_focus
    )
    
    if not dashboard_result.get('success'):
        # Fall back to text-only response
        return {
            'success': True,
            'has_chart': False,
            'data': status_data,
            'time_info': time_info,
            'message': dashboard_result.get('message', 'Chart generation not available')
        }
    
    # Store chart PNG in Redis for download
    chart_id = None
    if redis_client and dashboard_result.get('chart_bytes'):
        import uuid
        chart_id = str(uuid.uuid4())[:8]
        chart_b64 = dashboard_result.get('chart_base64', '')
        if chart_b64:
            redis_client.setex(f"chart:{chart_id}", 3600, chart_b64)  # 1 hour expiry
        logging.info(f"Chart stored in Redis: chart:{chart_id}")
    
    return {
        'success': True,
        'has_chart': True,
        'chart_id': chart_id,
        'chart_base64': dashboard_result.get('chart_base64'),
        'summary': dashboard_result.get('summary'),
        'data': status_data,
        'time_info': time_info,
        'total_power_kwh': dashboard_result.get('total_power_kwh', 0),
        'total_cost': dashboard_result.get('total_cost', 0)
    }