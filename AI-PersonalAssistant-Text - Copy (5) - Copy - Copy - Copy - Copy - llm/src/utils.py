
#✅ Intent classification, workflow nodes
# utils.py
import json
import logging
import time
import pandas as pd
import numpy as np
import openpyxl
from io import BytesIO
from datetime import datetime, timedelta
from dateutil.relativedelta import relativedelta
from openpyxl.styles import Font, PatternFill, Alignment
from typing import Dict, Any, Optional
from openai import OpenAI

from config import (
    OPENAI_API_KEY, OPENAI_MODEL, TARIFF_RATE, COLUMN_MAPPING
)
from config import COLUMN_MAPPING
from database import get_tables_for_time_range, engine, text

# Initialize OpenAI client
t_llm_init = time.time()
logging.info("🔄 Initializing OpenAI client...")
openai_client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None
if openai_client:
    logging.info(f"✅ OpenAI client initialized in {time.time() - t_llm_init:.2f} seconds")
else:
    logging.warning("⚠️  OpenAI API key not found - LLM features disabled")

# ==================== METRICS CALCULATIONS ====================

def _estimate_energy_from_power(df: pd.DataFrame, device_id: int, power_col: str = 'power') -> float:
    """Calculate energy consumption from power readings using trapezoidal integration."""
    logging.info(f"\n{'='*60}")
    logging.info(f"⚡ ENERGY CALCULATION START")
    logging.info(f"Device ID: {device_id}")
    logging.info(f"{'='*60}")
    
    if power_col not in df.columns or df[power_col].isna().all():
        logging.warning(f"❌ No valid power data for device_id: {device_id}")
        logging.info(f"{'='*60}\n")
        return 0.0
    
    time_column = 'datetime' if 'datetime' in df.columns else 'updatedtime'
    df = df.sort_values(time_column).copy()
    df[power_col] = pd.to_numeric(df[power_col], errors='coerce')
    df = df.dropna(subset=[power_col])
    
    if df.empty or len(df) < 2:
        logging.warning(f"❌ Insufficient data points: {len(df)}")
        logging.info(f"{'='*60}\n")
        return 0.0
    
    logging.info(f"📊 Data points: {len(df)}")
    logging.info(f"📊 Time range: {df[time_column].iloc[0]} to {df[time_column].iloc[-1]}")
    
    # Calculate time differences in hours
    time_diffs = df[time_column].diff().dt.total_seconds() / 3600
    power_values = df[power_col].values
    
    # Trapezoidal integration
    valid_mask = ~time_diffs.isna()
    time_diffs_clean = time_diffs[valid_mask].values
    power_avg = (power_values[:-1][valid_mask[1:].values] + power_values[1:][valid_mask[1:].values]) / 2
    energy_kwh = np.sum(power_avg * time_diffs_clean) if len(power_avg) > 0 else 0.0
    #energy_kwh = np.sum(power_values[:-1] * time_diffs_clean)  # Use power[i] × Δt[i]

    logging.info(f"⚡ Estimated energy: {energy_kwh:.2f} kWh")
    logging.info(f"💰 Cost (@ ₹{TARIFF_RATE}/kWh): ₹{energy_kwh * TARIFF_RATE:.2f}")
    logging.info(f"{'='*60}\n")
    return energy_kwh

def get_efficiency_rating(cop: Optional[float]) -> str:
    """Get efficiency rating based on COP value."""
    if cop is None:
        return "N/A"
    if cop > 4.0:
        return "Excellent"
    if cop > 3.0:
        return "Good"
    return "Poor"

# ==================== EXCEL REPORT GENERATION ====================

def get_actually_used_pins(device_id: int, time_info: Dict[str, Any]) -> set:
    """
    Check first 2-3 rows of data to see which pins actually exist in the JSON.
    Returns: set of pins like {'V14', 'V15', 'V18', ...}
    """
    logging.info(f"\n{'='*60}")
    logging.info(f"🔍 DETECTING ACTUALLY USED PINS")
    logging.info(f"Device ID: {device_id}")
    logging.info(f"{'='*60}")
    
    tables = get_tables_for_time_range(time_info)
    if not tables:
        logging.warning("⚠️  No tables available")
        return set()
    
    used_pins = set()
    
    # Check first table (most recent data)
    table = tables[0]
    json_column = 'device_value' if table == "device_data" else 'raw_value'
    time_column = 'datetime' if table == "device_data" else 'updatedtime'
    
    sql = f"""
    SELECT {json_column}
    FROM {table}
    WHERE device_id = :device_id
    ORDER BY {time_column} DESC
    LIMIT 3
    """
    try:
        with engine.connect() as conn:
            result = conn.execute(text(sql), {"device_id": device_id}).fetchall()
        
        if not result:
            logging.warning(f"⚠️  No data rows found in {table}")
            return used_pins
        
        logging.info(f"Checking {len(result)} sample rows from {table}")
        
        for idx, row in enumerate(result, 1):
            json_str = row[0]
            if json_str:
                try:
                    data = json.loads(json_str)
                    # Get all keys that start with 'V'
                    pins_in_row = {k for k in data.keys() if k.startswith('V')}
                    used_pins.update(pins_in_row)
                    logging.info(f"   Row {idx}: Found {len(pins_in_row)} pins")
                except json.JSONDecodeError:
                    logging.warning(f"   Row {idx}: Failed to parse JSON")
        
        logging.info(f"✅ Total unique pins found: {len(used_pins)}")
        logging.info(f"   Pins: {sorted(used_pins, key=lambda x: int(x[1:]) if x[1:].isdigit() else 999)}")
        logging.info(f"{'='*60}\n")
        
    except Exception as e:
        logging.error(f"❌ Failed to detect pins: {e}")
    
    return used_pins

def get_device_pin_mapping(cluster_id: int, device_id: int, used_pins: set = None) -> Dict[str, str]:
    """
    Fetch pin-to-name mapping from datastream table ONLY for pins that are actually used.
    
    Args:
        cluster_id: Cluster ID
        device_id: Device ID
        used_pins: Set of pins to map (e.g., {'V14', 'V15', 'V18'}). If None, maps all pins.
    
    Returns: {'V20': 'CH Return Temp', 'V19': 'CH Leaving Temp', ...}
    """
    logging.info(f"\n{'='*60}")
    logging.info(f"📌 FETCHING PIN MAPPING")
    logging.info(f"Cluster ID: {cluster_id}, Device ID: {device_id}")
    if used_pins:
        logging.info(f"Filtering for {len(used_pins)} used pins")
    logging.info(f"{'='*60}")
    
    sql = """
    SELECT pin, name, address
    FROM datastream
    WHERE cluster_id = :cluster_id AND isdelete = 0
    ORDER BY pin
    """
    
    pin_mapping = {}
    
    try:
        with engine.connect() as conn:
            result = conn.execute(text(sql), {"cluster_id": cluster_id}).fetchall()
        
        if not result:
            logging.warning(f"⚠️  No datastream found for cluster_id={cluster_id}")
            return pin_mapping
        
        logging.info(f"Found {len(result)} datastream entries")
        
        for row in result:
            pin = row[0]  # V20, V19, etc.
            
            # ✅ SKIP if this pin is not in the used_pins set
            if used_pins is not None and pin not in used_pins:
                continue
            
            name = row[1]  # Fallback name
            address_json = row[2]  # JSON string (ARRAY format!)
            
            pin_name = None
            
            # Parse address as JSON ARRAY first
            if address_json:
                try:
                    address_array = json.loads(address_json)
                    
                    if isinstance(address_array, list) and len(address_array) > 0:
                        # ✅ NEW: Iterate through ALL objects in the array
                        for address_obj in address_array:
                            if not isinstance(address_obj, dict):
                                continue
                            
                            # Check if this object's pin matches
                            obj_pin = address_obj.get('pin')
                            if obj_pin != pin:
                                continue
                            
                            # ✅ Check address-1, address-2, address-3, etc. IN ORDER
                            address_keys = sorted([k for k in address_obj.keys() if k.startswith('address-')])
                            
                            for addr_key in address_keys:
                                addr_data = address_obj[addr_key]
                                
                                if isinstance(addr_data, dict) and 'devices' in addr_data:
                                    devices_list = addr_data.get('devices', [])
                                    
                                    # ✅ Check if our device_id is in this address's devices
                                    if isinstance(devices_list, list) and device_id in devices_list:
                                        pin_name = addr_data.get('params')
                                        if pin_name:
                                            logging.info(f"   ✅ {pin} → {pin_name} (from {addr_key})")
                                            break  # Found in this address, stop checking others
                            
                            # If found pin_name in any address-X, stop checking other objects
                            if pin_name:
                                break
                
                except json.JSONDecodeError:
                    logging.warning(f"   ⚠️  Failed to parse JSON for pin {pin}")
            
            # Fallback to 'name' column if no address match
            if not pin_name and name:
                pin_name = name
                logging.info(f"   📝 {pin} → {pin_name} (from name column)")
            
            # Add to mapping
            if pin_name:
                pin_mapping[pin] = pin_name
            else:
                logging.warning(f"   ⚠️  No name found for pin {pin}, using pin as-is")
                pin_mapping[pin] = pin
        
        logging.info(f"✅ Total pins mapped: {len(pin_mapping)}")
        logging.info(f"{'='*60}\n")
        
    except Exception as e:
        logging.error(f"❌ Failed to fetch pin mapping: {e}")
    
    return pin_mapping


def generate_excel_report_in_memory(device_id: int, time_info: dict, user_query: str, device_name: str, device_type: int = 1, cluster_id: int = None) -> dict:
    """Generate Excel report in memory without saving to disk."""
    logging.info(f"\n{'='*80}")
    logging.info(f"📊 EXCEL REPORT GENERATION START")
    logging.info(f"{'='*80}")
    logging.info(f"Device ID: {device_id}")
    logging.info(f"Device Type: {device_type}")
    logging.info(f"Cluster ID: {cluster_id}")
    logging.info(f"Time range: {time_info.get('start_time')} to {time_info.get('end_time')}")
    
    t_start = time.time()
    
    # Parse datetime - handle both with and without microseconds
    def parse_iso_datetime(dt_str: str) -> datetime:
        """Parse ISO datetime string, handling optional microseconds."""
        if not dt_str:
            return datetime.now()
        # Remove microseconds if present (e.g., .310303)
        if '.' in dt_str:
            dt_str = dt_str.split('.')[0]
        try:
            return datetime.strptime(dt_str, '%Y-%m-%dT%H:%M:%S')
        except ValueError:
            # Try other formats
            for fmt in ['%Y-%m-%d %H:%M:%S', '%Y-%m-%d']:
                try:
                    return datetime.strptime(dt_str, fmt)
                except ValueError:
                    continue
            # Last resort: return current time
            logging.warning(f"⚠️ Could not parse datetime: {dt_str}, using current time")
            return datetime.now()
    
    start_dt = parse_iso_datetime(time_info['start_time'])
    end_dt = parse_iso_datetime(time_info['end_time'])
    
    tables = get_tables_for_time_range(time_info)
    if not tables:
        logging.error("❌ No tables found for time range")
        logging.info(f"{'='*80}\n")
        return {'excel_bytes': None, 'row_count': 0, 'success': False}
    
    logging.info(f"📋 Querying {len(tables)} tables")
    
    all_data = []
    
    for idx, table in enumerate(tables, 1):
        logging.info(f"[{idx}/{len(tables)}] Querying table: {table}")
        json_column = 'device_value' if table == "device_data" else 'raw_value'
        time_column = 'datetime' if table == "device_data" else 'updatedtime'
        
        sql = f"""
        SELECT device_id, {time_column}, {json_column}
        FROM {table}
        WHERE device_id = :device_id 
        AND {time_column} BETWEEN :start AND :end
        ORDER BY {time_column} ASC
        """
        
        params = {
            'device_id': device_id,
            'start': time_info['start_time'],
            'end': time_info['end_time']
        }
        try:
            with engine.connect() as connection:
                result = connection.execute(text(sql), params).fetchall()
                if result:
                    df = pd.DataFrame(result)
                    df.columns = ['device_id', 'timestamp', 'json_data']
                    all_data.append(df)
                    logging.info(f"   ✅ Fetched {len(df)} rows from {table}")
                else:
                    logging.info(f"   ⚠️  No data in {table}")
        except Exception as e:
            if "doesn't exist" not in str(e):
                logging.error(f"   ❌ Error querying {table}: {e}")
            else:
                logging.warning(f"   ⚠️  Table {table} doesn't exist (skipping)")
            continue
    
    if not all_data:
        logging.error("❌ No data found in any table")
        logging.info(f"{'='*80}\n")
        return {'excel_bytes': None, 'row_count': 0, 'success': False}
    
    df_combined = pd.concat(all_data, ignore_index=True)
    df_combined['timestamp'] = pd.to_datetime(df_combined['timestamp'])
    df_combined = df_combined.sort_values('timestamp')
    
    logging.info(f"📊 Total rows fetched: {len(df_combined)}")
    
    def parse_json_safe(json_str):
        try:
            return json.loads(json_str) if json_str else {}
        except:
            return {}
    
    df_combined['parsed_data'] = df_combined['json_data'].apply(parse_json_safe)

    # ✅ STEP 1: Detect actually used pins from data
    used_pins = get_actually_used_pins(device_id, time_info)
    
    # ✅ STEP 2: Get pin mapping ONLY for used pins
    if cluster_id and used_pins:
        column_mapping = get_device_pin_mapping(cluster_id, device_id, used_pins=used_pins)
        logging.info(f"📌 Using filtered pin mapping: {len(column_mapping)} pins (from {len(used_pins)} detected)")
    elif cluster_id:
        column_mapping = get_device_pin_mapping(cluster_id, device_id, used_pins=None)
        logging.info(f"📌 Using full pin mapping: {len(column_mapping)} pins")
    else:
        logging.warning("⚠️  No cluster_id provided, using raw pin names")
        column_mapping = {}
    
    # Group by hour
    logging.info(f"🕐 Grouping data by hour...")
    hourly_data = []
    current_hour = start_dt.replace(minute=0, second=0, microsecond=0)
    
    hour_count = 0
    while current_hour <= end_dt:
        next_hour = current_hour + timedelta(hours=1)
        
        valid_row = None
        valid_timestamp = None
        found_exact = False
        
        # ✅ STEP 1: Try to find data at EXACT hour mark (e.g., 16:00:00)
        exact_time_df = df_combined[df_combined['timestamp'] == current_hour]
        
        if not exact_time_df.empty:
            for idx in exact_time_df.index:
                row_data = exact_time_df.loc[idx, 'parsed_data']
                # Check if row_data is a valid dict before accessing .values()
                if isinstance(row_data, dict) and row_data and any(v != '0' and v != 0 and v != '' for v in row_data.values() if v):
                    valid_row = row_data
                    valid_timestamp = current_hour  # Use exact hour
                    found_exact = True
                    logging.debug(f"   ✅ Exact: {current_hour}")
                    break
        
        # ✅ STEP 2: If no exact match, find MOST RECENT row in PREVIOUS hour window
        if not valid_row:
            # Look for data between previous_hour and current_hour (excluding current_hour)
            previous_hour = current_hour - timedelta(hours=1)
            prev_hour_df = df_combined[
                (df_combined['timestamp'] > previous_hour) & 
                (df_combined['timestamp'] < current_hour)
            ]
            
            if not prev_hour_df.empty:
                # Sort by timestamp descending to get the most recent
                prev_hour_df_sorted = prev_hour_df.sort_values('timestamp', ascending=False)
                
                for idx in prev_hour_df_sorted.index:
                    row_data = prev_hour_df_sorted.loc[idx, 'parsed_data']
                    # Check if row_data is a valid dict before accessing .values()
                    if isinstance(row_data, dict) and row_data and any(v != '0' and v != 0 and v != '' for v in row_data.values() if v):
                        valid_row = row_data
                        actual_time = prev_hour_df_sorted.loc[idx, 'timestamp']
                        valid_timestamp = current_hour  # ✅ Display as exact hour
                        logging.debug(f"   ⏰ Fallback: {actual_time} → displayed as {current_hour}")
                        break
        
        # ✅ STEP 3: Add to report if we found data
        if valid_row and valid_timestamp:
            hour_count += 1
            row_dict = {
                'Device Name': device_name,
                'Time': valid_timestamp.strftime('%b %d, %Y, %H:%M:%S')  # Always shows exact hour
            }
            
            if column_mapping:
                # Use dynamic pin mapping (ONLY for pins that exist in data)
                for pin, pin_name in column_mapping.items():
                    value = valid_row.get(pin, 0) if isinstance(valid_row, dict) else 0
                    
                    # ✅ Handle nested dictionaries (convert to string for Excel)
                    if isinstance(value, dict):
                        value = ', '.join(f"{k}:{v}" for k, v in value.items())
                    # Convert to proper type
                    elif isinstance(value, str):
                        try:
                            value = float(value) if '.' in value else int(value)
                        except:
                            pass
                    row_dict[pin_name] = value
            else:
                # If no mapping, add all JSON keys as-is (filtered by used_pins)
                if isinstance(valid_row, dict):
                    for key, value in valid_row.items():
                        if key != 'slave_id':  # Skip slave_id
                            # Only include if in used_pins (if available)
                            if not used_pins or key in used_pins:
                                # ✅ Handle nested dictionaries
                                if isinstance(value, dict):
                                    value = ', '.join(f"{k}:{v}" for k, v in value.items())
                                row_dict[key] = value
            
            hourly_data.append(row_dict)
        
        current_hour = next_hour
    
    logging.info(f"   Processed {hour_count} hours with valid data")
    
    if not hourly_data:
        logging.error("❌ No valid hourly data found")
        logging.info(f"{'='*80}\n")
        return {'excel_bytes': None, 'row_count': 0, 'success': False}
    
    df_report = pd.DataFrame(hourly_data)
    logging.info(f"📊 Generated report with {len(df_report)} rows and {len(df_report.columns)} columns")
    
    # Create Excel in memory
    logging.info(f"📝 Creating Excel workbook...")
    output = BytesIO()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = f"{device_name} Report"
    
    header_fill = PatternFill(start_color="366092", end_color="366092", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF", size=11)
    avg_fill = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
    avg_font = Font(bold=True, size=11)
    
    # ✅ Create headers with pin names - e.g., "Frequency (V1)"
    headers = list(df_report.columns)
    
    # Create reverse mapping: parameter_name -> pin (e.g., "Frequency" -> "V1")
    param_to_pin = {}
    if column_mapping:
        for pin, param_name in column_mapping.items():
            param_to_pin[param_name] = pin
    
    # Create headers with pin names
    headers_with_pins = []
    for header in headers:
        if header in ['Device Name', 'Time']:
            headers_with_pins.append(header)
        elif header in param_to_pin:
            headers_with_pins.append(f"{header} ({param_to_pin[header]})")
        else:
            headers_with_pins.append(header)
    
    # Write headers
    for col_idx, header in enumerate(headers_with_pins, 1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')
    
    # Write data rows
    for row_idx, row_data in enumerate(df_report.itertuples(index=False), 2):
        for col_idx, value in enumerate(row_data, 1):
            cell = ws.cell(row=row_idx, column=col_idx, value=value)
            cell.alignment = Alignment(horizontal='center', vertical='center')
    
    # ✅ Add empty row and Average row at the end
    data_end_row = len(df_report) + 1  # +1 for header
    empty_row = data_end_row + 1
    avg_row = data_end_row + 2
    
    # Empty row (leave blank for readability)
    for col_idx in range(1, len(headers) + 1):
        ws.cell(row=empty_row, column=col_idx, value="")
    
    # Average row
    for col_idx, header in enumerate(headers, 1):
        cell = ws.cell(row=avg_row, column=col_idx)
        cell.fill = avg_fill
        cell.font = avg_font
        cell.alignment = Alignment(horizontal='center', vertical='center')
        
        if header == 'Device Name':
            cell.value = "AVERAGE"
        elif header == 'Time':
            cell.value = ""
        else:
            # ✅ Calculate average based on ACTUAL VALUES, not column name
            try:
                column_data = df_report[header]
                numeric_values = []
                has_multiline_ryb = False  # Only true for "R:...\nY:...\nB:..." format
                
                for val in column_data:
                    if isinstance(val, (int, float)):
                        numeric_values.append(val)
                    elif isinstance(val, str):
                        # Check if it's multi-line RYB format (can't average)
                        if '\n' in val and ('R:' in val or 'Y:' in val or 'B:' in val):
                            has_multiline_ryb = True
                            continue
                        # Try to parse as number
                        try:
                            numeric_values.append(float(val))
                        except:
                            continue
                
                # If column has multi-line RYB values, show "-"
                if has_multiline_ryb and not numeric_values:
                    cell.value = "-"
                elif numeric_values:
                    # Calculate average of numeric values
                    avg_value = sum(numeric_values) / len(numeric_values)
                    cell.value = round(avg_value, 2)
                else:
                    cell.value = "-"
            except Exception as e:
                cell.value = "-"
    
    # Auto-adjust column widths
    for column in ws.columns:
        max_length = 0
        column_letter = column[0].column_letter
        for cell in column:
            try:
                if len(str(cell.value)) > max_length:
                    max_length = len(str(cell.value))
            except:
                pass
        adjusted_width = min(max_length + 2, 50)
        ws.column_dimensions[column_letter].width = adjusted_width
    
    wb.save(output)
    output.seek(0)
    
    excel_bytes = output.getvalue()
    file_size_kb = len(excel_bytes) / 1024
    
    logging.info(f"✅ Excel generated successfully:")
    logging.info(f"   Size: {file_size_kb:.2f} KB")
    logging.info(f"   Rows: {len(df_report)}")
    logging.info(f"   Columns: {len(df_report.columns)}")
    logging.info(f"   Time taken: {time.time() - t_start:.2f} seconds")
    logging.info(f"{'='*80}\n")
    
    return {
        'excel_bytes': excel_bytes,
        'row_count': len(df_report),
        'success': True
    }

# ==================== LLM HELPER FUNCTIONS ====================

def parse_recommendation_response(user_message: str, last_recommendation: str) -> Dict[str, Any]:
    """Use LLM to determine if user is accepting/rejecting recommendation."""
    if not last_recommendation or not openai_client:
        return {'action': 'new_query', 'query': user_message}
    
    logging.debug(f"🤖 Parsing user response to recommendation...")
    
    prompt = f"""
    Determine user's intent.
    
    Previous Recommendation: "{last_recommendation}"
    User's Response: "{user_message}"
    
    1. ACCEPT - User wants to proceed ("yes", "ok", "sure", "go ahead", "give me")
    2. REJECT - User doesn't want it ("no", "nope", "skip")
    3. NEW_QUERY - User asking something different
    
    Return JSON:
    {{
        "action": "accept" or "reject" or "new_query",
        "extracted_query": "full recommendation if accepted",
        "reasoning": "brief explanation"
    }}
    """
    
    try:
        response = openai_client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
            max_tokens=150,
            temperature=0
        )
        
        result = json.loads(response.choices[0].message.content)
        action = result.get('action', 'new_query')
        reasoning = result.get('reasoning', '')
        
        logging.info(f"🤖 LLM determined action: {action} - {reasoning}")
        
        if action == 'accept':
            extracted_query = result.get('extracted_query', last_recommendation)
            return {'action': 'accept', 'query': extracted_query.replace('?', '').strip()}
        elif action == 'reject':
            return {'action': 'reject', 'query': None}
        else:
            return {'action': 'new_query', 'query': user_message}
    except Exception as e:
        logging.error(f"❌ LLM parsing failed: {e}, treating as new query")
        return {'action': 'new_query', 'query': user_message}


def _get_efficiency_note(rating: str) -> str:
    """Generate note based on efficiency rating."""
    if rating == "Excellent":
        return "Operating at optimal efficiency."
    elif rating == "Good":
        return "Performance is within acceptable range."
    elif rating == "Poor":
        return "Need maintenance for chiller."
    else:
        return "Efficiency data unavailable."


# ==================== FULL DATA REPORT (ALL ROWS) ====================

def generate_full_data_report_in_memory(device_id: int, time_info: dict, user_query: str, device_name: str, device_type: int = 1, cluster_id: int = None) -> dict:
    """
    Generate Excel report with ALL data rows (no hourly aggregation).
    Used when user asks for "full", "whole", "entire", "all" data.
    """
    logging.info(f"\n{'='*80}")
    logging.info(f"📊 FULL DATA REPORT GENERATION START (ALL ROWS)")
    logging.info(f"{'='*80}")
    logging.info(f"Device ID: {device_id}")
    logging.info(f"Device Type: {device_type}")
    logging.info(f"Cluster ID: {cluster_id}")
    logging.info(f"Time range: {time_info.get('start_time')} to {time_info.get('end_time')}")
    
    t_start = time.time()
    
    # Parse datetime
    def parse_iso_datetime(dt_str: str) -> datetime:
        if not dt_str:
            return datetime.now()
        if '.' in dt_str:
            dt_str = dt_str.split('.')[0]
        try:
            return datetime.strptime(dt_str, '%Y-%m-%dT%H:%M:%S')
        except ValueError:
            for fmt in ['%Y-%m-%d %H:%M:%S', '%Y-%m-%d']:
                try:
                    return datetime.strptime(dt_str, fmt)
                except ValueError:
                    continue
            return datetime.now()
    
    start_dt = parse_iso_datetime(time_info['start_time'])
    end_dt = parse_iso_datetime(time_info['end_time'])
    
    tables = get_tables_for_time_range(time_info)
    if not tables:
        logging.error("❌ No tables found for time range")
        return {'excel_bytes': None, 'row_count': 0, 'success': False}
    
    logging.info(f"📋 Querying {len(tables)} tables for FULL data")
    
    all_data = []
    
    for idx, table in enumerate(tables, 1):
        logging.info(f"[{idx}/{len(tables)}] Querying table: {table}")
        json_column = 'device_value' if table == "device_data" else 'raw_value'
        time_column = 'datetime' if table == "device_data" else 'updatedtime'
        
        sql = f"""
        SELECT device_id, {time_column}, {json_column}
        FROM {table}
        WHERE device_id = :device_id 
        AND {time_column} BETWEEN :start AND :end
        ORDER BY {time_column} ASC
        """
        
        params = {
            'device_id': device_id,
            'start': time_info['start_time'],
            'end': time_info['end_time']
        }
        try:
            with engine.connect() as connection:
                result = connection.execute(text(sql), params).fetchall()
                if result:
                    df = pd.DataFrame(result)
                    df.columns = ['device_id', 'timestamp', 'json_data']
                    all_data.append(df)
                    logging.info(f"   ✅ Fetched {len(df)} rows from {table}")
                else:
                    logging.info(f"   ⚠️  No data in {table}")
        except Exception as e:
            if "doesn't exist" not in str(e):
                logging.error(f"   ❌ Error querying {table}: {e}")
            continue
    
    if not all_data:
        logging.error("❌ No data found in any table")
        return {'excel_bytes': None, 'row_count': 0, 'success': False}
    
    df_combined = pd.concat(all_data, ignore_index=True)
    df_combined['timestamp'] = pd.to_datetime(df_combined['timestamp'])
    df_combined = df_combined.sort_values('timestamp')
    
    logging.info(f"📊 Total rows fetched: {len(df_combined)}")
    
    def parse_json_safe(json_str):
        try:
            return json.loads(json_str) if json_str else {}
        except:
            return {}
    
    df_combined['parsed_data'] = df_combined['json_data'].apply(parse_json_safe)
    
    # Get pin mapping
    if cluster_id:
        column_mapping = get_device_pin_mapping(cluster_id, device_id, used_pins=None)
        logging.info(f"📌 Using pin mapping: {len(column_mapping)} pins")
    else:
        column_mapping = {}
    
    # Create reverse mapping: parameter_name -> pin
    param_to_pin = {}
    if column_mapping:
        for pin, param_name in column_mapping.items():
            param_to_pin[param_name] = pin
    
    # ✅ Process ALL rows (no hourly aggregation, NO FILTERING)
    logging.info(f"📝 Processing ALL {len(df_combined)} rows (no aggregation, no filtering)...")
    all_rows_data = []
    
    for idx, row in df_combined.iterrows():
        row_data = row['parsed_data']
        
        # ✅ FULL DATA: Include ALL rows - handle non-dict data gracefully
        row_dict = {
            'Device Name': device_name,
            'Time': row['timestamp'].strftime('%Y-%m-%d %H:%M:%S')
        }
        
        # Check if row_data is a valid dictionary
        if not isinstance(row_data, dict):
            # If not a dict, add empty values for all columns
            if column_mapping:
                for pin, pin_name in column_mapping.items():
                    row_dict[pin_name] = 0
            all_rows_data.append(row_dict)
            continue
        
        if column_mapping:
            for pin, pin_name in column_mapping.items():
                value = row_data.get(pin, 0) if isinstance(row_data, dict) else 0
                if isinstance(value, dict):
                    value = ', '.join(f"{k}:{v}" for k, v in value.items())
                elif isinstance(value, str):
                    try:
                        value = float(value) if '.' in value else int(value)
                    except:
                        pass
                row_dict[pin_name] = value
        else:
            if isinstance(row_data, dict):
                for key, value in row_data.items():
                    if key != 'slave_id':
                        if isinstance(value, dict):
                            value = ', '.join(f"{k}:{v}" for k, v in value.items())
                        row_dict[key] = value
        
        all_rows_data.append(row_dict)
    
    logging.info(f"   Processed {len(all_rows_data)} valid rows")
    
    if not all_rows_data:
        logging.error("❌ No valid data rows found")
        return {'excel_bytes': None, 'row_count': 0, 'success': False}
    
    df_report = pd.DataFrame(all_rows_data)
    logging.info(f"📊 Generated FULL report with {len(df_report)} rows and {len(df_report.columns)} columns")
    
    # Create Excel
    output = BytesIO()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = f"{device_name} Full Report"
    
    header_fill = PatternFill(start_color="366092", end_color="366092", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF", size=11)
    avg_fill = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
    avg_font = Font(bold=True, size=11)
    
    # Create headers with pin names
    headers = list(df_report.columns)
    headers_with_pins = []
    for header in headers:
        if header in ['Device Name', 'Time']:
            headers_with_pins.append(header)
        elif header in param_to_pin:
            headers_with_pins.append(f"{header} ({param_to_pin[header]})")
        else:
            headers_with_pins.append(header)
    
    # Write headers
    for col_idx, header in enumerate(headers_with_pins, 1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')
    
    # Write data rows
    for row_idx, row_data in enumerate(df_report.itertuples(index=False), 2):
        for col_idx, value in enumerate(row_data, 1):
            cell = ws.cell(row=row_idx, column=col_idx, value=value)
            cell.alignment = Alignment(horizontal='center', vertical='center')
    
    # Add empty row and Average row
    data_end_row = len(df_report) + 1
    empty_row = data_end_row + 1
    avg_row = data_end_row + 2
    
    for col_idx in range(1, len(headers) + 1):
        ws.cell(row=empty_row, column=col_idx, value="")
    
    for col_idx, header in enumerate(headers, 1):
        cell = ws.cell(row=avg_row, column=col_idx)
        cell.fill = avg_fill
        cell.font = avg_font
        cell.alignment = Alignment(horizontal='center', vertical='center')
        
        if header == 'Device Name':
            cell.value = "AVERAGE"
        elif header == 'Time':
            cell.value = ""
        else:
            # ✅ Calculate average based on ACTUAL VALUES, not column name
            try:
                column_data = df_report[header]
                numeric_values = []
                has_multiline_ryb = False  # Only true for "R:...\nY:...\nB:..." format
                
                for val in column_data:
                    if isinstance(val, (int, float)):
                        numeric_values.append(val)
                    elif isinstance(val, str):
                        # Check if it's multi-line RYB format (can't average)
                        if '\n' in val and ('R:' in val or 'Y:' in val or 'B:' in val):
                            has_multiline_ryb = True
                            continue
                        # Try to parse as number
                        try:
                            numeric_values.append(float(val))
                        except:
                            continue
                
                # If column has multi-line RYB values, show "-"
                if has_multiline_ryb and not numeric_values:
                    cell.value = "-"
                elif numeric_values:
                    # Calculate average of numeric values
                    avg_value = sum(numeric_values) / len(numeric_values)
                    cell.value = round(avg_value, 2)
                else:
                    cell.value = "-"
            except:
                cell.value = "-"
    
    # Auto-adjust column widths
    for column in ws.columns:
        max_length = 0
        column_letter = column[0].column_letter
        for cell in column:
            try:
                if len(str(cell.value)) > max_length:
                    max_length = len(str(cell.value))
            except:
                pass
        adjusted_width = min(max_length + 2, 50)
        ws.column_dimensions[column_letter].width = adjusted_width
    
    wb.save(output)
    output.seek(0)
    
    excel_bytes = output.getvalue()
    file_size_kb = len(excel_bytes) / 1024
    
    logging.info(f"✅ FULL Excel generated successfully:")
    logging.info(f"   Size: {file_size_kb:.2f} KB")
    logging.info(f"   Rows: {len(df_report)}")
    logging.info(f"   Columns: {len(df_report.columns)}")
    logging.info(f"   Time taken: {time.time() - t_start:.2f} seconds")
    logging.info(f"{'='*80}\n")
    
    return {
        'excel_bytes': excel_bytes,
        'row_count': len(df_report),
        'success': True
    }


# ==================== FORMAT CONVERSION FUNCTIONS ====================

def convert_excel_to_pdf(excel_bytes: bytes, title: str = "Report") -> bytes:
    """Convert Excel bytes to PDF bytes with dynamic orientation based on columns."""
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import letter, landscape, A4, A3
        from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import inch
        
        # Read Excel data
        df = pd.read_excel(BytesIO(excel_bytes))
        num_cols = len(df.columns)
        num_rows = len(df)
        
        logging.info(f"📄 Converting Excel to PDF: {num_rows} rows, {num_cols} columns")
        
        # Dynamic orientation and page size based on column count
        if num_cols <= 6:
            page_size = letter
            available_width = 7.5 * inch
            orientation = "portrait"
        elif num_cols <= 10:
            page_size = landscape(A4)
            available_width = 10.5 * inch
            orientation = "landscape A4"
        else:
            page_size = landscape(A3)
            available_width = 15.5 * inch
            orientation = "landscape A3"
        
        logging.info(f"📐 Using {orientation} for {num_cols} columns")
        
        # Create PDF in memory
        output = BytesIO()
        doc = SimpleDocTemplate(output, pagesize=page_size, 
                               leftMargin=0.3*inch, rightMargin=0.3*inch,
                               topMargin=0.4*inch, bottomMargin=0.4*inch)
        
        elements = []
        styles = getSampleStyleSheet()
        
        # Title
        title_style = ParagraphStyle(
            'CustomTitle',
            parent=styles['Heading1'],
            fontSize=14,
            spaceAfter=8,
            alignment=1
        )
        elements.append(Paragraph(f"{title} Report", title_style))
        
        # Time range subtitle - get from data rows, excluding AVERAGE
        subtitle_style = ParagraphStyle(
            'Subtitle',
            parent=styles['Normal'],
            fontSize=9,
            spaceAfter=12,
            alignment=1,
            textColor=colors.grey
        )
        if 'Time' in df.columns and len(df) > 0:
            # Find first and last non-AVERAGE rows for time range
            first_time = None
            last_time = None
            
            for idx in range(len(df)):
                device_val = str(df['Device Name'].iloc[idx]).upper() if 'Device Name' in df.columns else ""
                if device_val != "AVERAGE":
                    time_val = df['Time'].iloc[idx]
                    if not pd.isna(time_val):
                        if first_time is None:
                            first_time = time_val
                        last_time = time_val
            
            if first_time and last_time:
                elements.append(Paragraph(f"Time Range: {first_time} to {last_time}", subtitle_style))
        
        elements.append(Spacer(1, 6))
        
        # ✅ Create wrapped header using Paragraph for proper line breaks
        def create_header_paragraph(header, font_size):
            """Create a Paragraph for header with proper line breaks."""
            from reportlab.lib.styles import ParagraphStyle
            header_para_style = ParagraphStyle(
                'HeaderCell',
                fontName='Helvetica-Bold',
                fontSize=font_size,
                textColor=colors.whitesmoke,
                alignment=1,  # Center
                leading=font_size + 2  # Line spacing
            )
            # Replace any existing newlines and wrap long headers
            header = str(header).replace('\n', ' ')
            
            # Break long headers into lines
            if len(header) > 12:
                words = header.replace('(', ' (').replace(')', ') ').split()
                lines = []
                current_line = ""
                max_chars = 10 if num_cols > 14 else 12
                
                for word in words:
                    word = word.strip()
                    if not word:
                        continue
                    if len(current_line) > 0 and len(current_line + " " + word) > max_chars:
                        lines.append(current_line.strip())
                        current_line = word
                    else:
                        current_line = (current_line + " " + word).strip()
                if current_line:
                    lines.append(current_line.strip())
                
                # Use <br/> for line breaks in Paragraph
                header_text = '<br/>'.join(lines)
            else:
                header_text = header
            
            return Paragraph(header_text, header_para_style)
        
        # Format cell value for display
        def format_cell_value(val, header, is_average_row=False):
            """Format cell values, especially RYB phase values."""
            if pd.isna(val):
                return ""
            
            str_val = str(val)
            
            # For AVERAGE row: pass through whatever value was calculated in Excel
            if is_average_row:
                if str_val == "-":
                    return "-"
                # Pass through the calculated value
            
            # Check if this is an RYB value with multi-line format
            if 'R:' in str_val and ('Y:' in str_val or 'B:' in str_val):
                try:
                    parts = str_val.replace(' ', '').split(',')
                    r_val = y_val = b_val = "0"
                    for part in parts:
                        part = part.strip()
                        if part.startswith('R:'):
                            r_val = part[2:]
                        elif part.startswith('Y:'):
                            y_val = part[2:]
                        elif part.startswith('B:'):
                            b_val = part[2:]
                    
                    try:
                        r_num = float(r_val)
                        y_num = float(y_val)
                        b_num = float(b_val)
                        return f"R:{r_num:.2f}\nY:{y_num:.2f}\nB:{b_num:.2f}"
                    except:
                        return f"R:{r_val}\nY:{y_val}\nB:{b_val}"
                except:
                    pass
            
            if isinstance(val, float):
                return f"{val:.2f}"
            
            return str_val
        
        # Font sizes - smaller for more columns
        if num_cols > 20:
            header_font_size = 5
            data_font_size = 5
        elif num_cols > 14:
            header_font_size = 6
            data_font_size = 6
        elif num_cols > 10:
            header_font_size = 7
            data_font_size = 7
        else:
            header_font_size = 8
            data_font_size = 8
        
        # ✅ Create header row with Paragraph elements for proper wrapping
        headers = [create_header_paragraph(h, header_font_size) for h in df.columns]
        table_data = [headers]
        
        # Process data rows
        for row_idx, (_, row) in enumerate(df.iterrows()):
            row_data = []
            # Check if this is AVERAGE row
            is_avg_row = False
            if len(row) > 0:
                first_val = str(row.iloc[0]).upper() if not pd.isna(row.iloc[0]) else ""
                is_avg_row = first_val == "AVERAGE"
            
            for col_idx, val in enumerate(row):
                formatted = format_cell_value(val, df.columns[col_idx], is_avg_row)
                row_data.append(formatted)
            table_data.append(row_data)
        
        # Calculate column widths - narrower for more columns
        col_widths = []
        width_multiplier = 1.0 if num_cols <= 14 else (0.85 if num_cols <= 20 else 0.7)
        
        for col_idx, header in enumerate(df.columns):
            header_str = str(header).lower()
            
            if 'device' in header_str or 'name' in header_str:
                base_width = 1.0 * inch * width_multiplier
            elif 'time' in header_str:
                base_width = 1.2 * inch * width_multiplier
            elif 'ryb' in header_str or 'phase' in header_str:
                base_width = 0.7 * inch * width_multiplier
            elif 'energy' in header_str or 'kwh' in header_str:
                base_width = 0.65 * inch * width_multiplier
            else:
                base_width = 0.55 * inch * width_multiplier
            
            col_widths.append(base_width)
        
        # Scale widths to fit
        total_width = sum(col_widths)
        if total_width > available_width:
            scale = available_width / total_width
            col_widths = [w * scale for w in col_widths]
        elif total_width < available_width * 0.85:
            scale = (available_width * 0.9) / total_width
            col_widths = [w * scale for w in col_widths]
        
        # Create table
        table = Table(table_data, colWidths=col_widths, repeatRows=1)
        
        # Style table - note: header row uses Paragraph elements with their own style
        style = TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#366092')),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, 0), header_font_size),
            ('FONTSIZE', (0, 1), (-1, -1), data_font_size),
            ('TOPPADDING', (0, 0), (-1, -1), 3),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
            ('LEFTPADDING', (0, 0), (-1, -1), 2),
            ('RIGHTPADDING', (0, 0), (-1, -1), 2),
            ('BACKGROUND', (0, 1), (-1, -1), colors.white),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.grey),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#f5f5f5')]),
        ])
        
        # Highlight AVERAGE row
        for i, row in enumerate(table_data):
            if i == 0:
                continue  # Skip header row (contains Paragraph objects)
            if row and str(row[0]).upper() == "AVERAGE":
                style.add('BACKGROUND', (0, i), (-1, i), colors.HexColor('#C6EFCE'))
                style.add('FONTNAME', (0, i), (-1, i), 'Helvetica-Bold')
        
        table.setStyle(style)
        elements.append(table)
        
        doc.build(elements)
        output.seek(0)
        
        logging.info(f"✅ PDF generated successfully ({num_rows} rows, {num_cols} cols, {orientation})")
        return output.getvalue()
        
    except ImportError as e:
        logging.error(f"❌ PDF conversion requires reportlab: {e}")
        return None
    except Exception as e:
        logging.error(f"❌ PDF conversion failed: {e}")
        import traceback
        traceback.print_exc()
        return None


def convert_excel_to_doc(excel_bytes: bytes, title: str = "Report") -> bytes:
    """Convert Excel bytes to DOCX bytes with dynamic orientation."""
    try:
        from docx import Document
        from docx.shared import Inches, Pt, RGBColor, Twips
        from docx.enum.table import Wd_Table_Alignment
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.enum.section import WD_ORIENT
        from docx.oxml.ns import nsdecls
        from docx.oxml import parse_xml
        
        # Read Excel data
        df = pd.read_excel(BytesIO(excel_bytes))
        num_cols = len(df.columns)
        num_rows = len(df)
        
        logging.info(f"📝 Converting Excel to DOCX: {num_rows} rows, {num_cols} columns")
        
        # Create Word document
        doc = Document()
        
        # Set orientation based on column count
        section = doc.sections[0]
        if num_cols >= 7:
            # Landscape for many columns
            section.orientation = WD_ORIENT.LANDSCAPE
            section.page_width = Inches(14)  # Wider for more columns
            section.page_height = Inches(8.5)
            orientation = "landscape"
        else:
            # Portrait for fewer columns
            section.orientation = WD_ORIENT.PORTRAIT
            section.page_width = Inches(8.5)
            section.page_height = Inches(11)
            orientation = "portrait"
        
        logging.info(f"📐 Using {orientation} for {num_cols} columns")
        
        # Set smaller margins for more space
        section.left_margin = Inches(0.5)
        section.right_margin = Inches(0.5)
        section.top_margin = Inches(0.5)
        section.bottom_margin = Inches(0.5)
        
        # Add title
        title_para = doc.add_heading(f"{title} Report", level=1)
        title_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        
        # Add time range if available
        if 'Time' in df.columns and len(df) > 0:
            first_time = df['Time'].iloc[0] if not pd.isna(df['Time'].iloc[0]) else ""
            last_time = df['Time'].iloc[-1] if len(df) > 1 and not pd.isna(df['Time'].iloc[-1]) else first_time
            if first_time:
                time_para = doc.add_paragraph(f"Time Range: {first_time} to {last_time}")
                time_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
                for run in time_para.runs:
                    run.font.size = Pt(10)
                    run.font.color.rgb = RGBColor(128, 128, 128)
        
        doc.add_paragraph()  # Spacer
        
        # Format RYB values
        def format_value(val):
            if pd.isna(val):
                return ""
            
            str_val = str(val)
            
            # Check if this is an RYB value
            if 'R:' in str_val and ('Y:' in str_val or 'B:' in str_val):
                try:
                    parts = str_val.replace(' ', '').split(',')
                    r_val = y_val = b_val = "0"
                    for part in parts:
                        part = part.strip()
                        if part.startswith('R:'):
                            r_val = part[2:]
                        elif part.startswith('Y:'):
                            y_val = part[2:]
                        elif part.startswith('B:'):
                            b_val = part[2:]
                    try:
                        return f"R:{float(r_val):.2f} Y:{float(y_val):.2f} B:{float(b_val):.2f}"
                    except:
                        return f"R:{r_val} Y:{y_val} B:{b_val}"
                except:
                    pass
            
            if isinstance(val, float):
                return f"{val:.2f}"
            
            return str_val
        
        # Create table
        table = doc.add_table(rows=num_rows + 1, cols=num_cols)
        table.style = 'Table Grid'
        table.alignment = Wd_Table_Alignment.CENTER
        
        # Dynamic font size based on columns
        if num_cols > 12:
            header_size = Pt(7)
            data_size = Pt(6)
        elif num_cols > 8:
            header_size = Pt(8)
            data_size = Pt(7)
        else:
            header_size = Pt(9)
            data_size = Pt(8)
        
        # ✅ Add headers with EXACT names from Excel (no shortening)
        header_row = table.rows[0]
        for col_idx, header in enumerate(df.columns):
            cell = header_row.cells[col_idx]
            cell.text = str(header)
            # Style header
            shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="366092"/>')
            cell._tc.get_or_add_tcPr().append(shading)
            for paragraph in cell.paragraphs:
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                for run in paragraph.runs:
                    run.font.bold = True
                    run.font.color.rgb = RGBColor(255, 255, 255)
                    run.font.size = header_size
        
        # Add data rows
        for row_idx, (_, row) in enumerate(df.iterrows(), 1):
            table_row = table.rows[row_idx]
            is_average_row = False
            
            for col_idx, val in enumerate(row):
                cell = table_row.cells[col_idx]
                formatted_val = format_value(val)
                cell.text = formatted_val
                
                if col_idx == 0 and str(val).upper() == "AVERAGE":
                    is_average_row = True
                
                for paragraph in cell.paragraphs:
                    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    for run in paragraph.runs:
                        run.font.size = data_size
            
            # Style AVERAGE row
            if is_average_row:
                for cell in table_row.cells:
                    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="C6EFCE"/>')
                    cell._tc.get_or_add_tcPr().append(shading)
                    for paragraph in cell.paragraphs:
                        for run in paragraph.runs:
                            run.font.bold = True
            
            # Alternate row colors
            elif row_idx % 2 == 0:
                for cell in table_row.cells:
                    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="F5F5F5"/>')
                    cell._tc.get_or_add_tcPr().append(shading)
        
        # Save to bytes
        output = BytesIO()
        doc.save(output)
        output.seek(0)
        
        logging.info(f"✅ DOCX generated successfully ({num_rows} rows, {num_cols} cols, {orientation})")
        return output.getvalue()
        
    except ImportError as e:
        logging.error(f"❌ DOCX conversion requires python-docx: {e}")
        return None
    except Exception as e:
        logging.error(f"❌ DOCX conversion failed: {e}")
        import traceback
        traceback.print_exc()
        return None