import re
from graphlib import TopologicalSorter
from typing import Dict, List, Set, Any

class DB2DDLSorter:
    def __init__(self, input_file: str, output_file: str):
        self.input_file = input_file
        self.output_file = output_file
        
        # =========================================================================
        # 1. 19 種物件種類的 Regex 映射字典 (請在此填入公司機密的 Regex 語法)
        # =========================================================================
        self.regex_patterns = {
            "CREATE TABLE": re.compile(r"^CREATE\s+TABLE\s+(\w+\.\w+)", re.IGNORECASE),
            "CREATE SUMMARY": re.compile(r"^CREATE\s+SUMMARY\s+TABLE\s+(\w+\.\w+)", re.IGNORECASE),
            "CREATE GLOBAL": re.compile(r"^CREATE\s+GLOBAL\s+TEMPORARY\s+TABLE\s+(\w+\.\w+)", re.IGNORECASE),
            "CREATE VIEW": re.compile(r"^CREATE\s+VIEW\s+(\w+\.\w+)", re.IGNORECASE),
            "CREATE UNIQUE INDEX": re.compile(r"^CREATE\s+UNIQUE\s+INDEX\s+(\w+\.\w+)", re.IGNORECASE),
            "ALTER TABLE": re.compile(r"^ALTER\s+TABLE\s+(\w+\.\w+)", re.IGNORECASE),
            "REFRESH TABLE": re.compile(r"^REFRESH\s+TABLE\s+(\w+\.\w+)", re.IGNORECASE),
            "CREATE SEQUENCE": re.compile(r"^CREATE\s+SEQUENCE\s+(\w+\.\w+)", re.IGNORECASE),
            "ALTER SEQUENCE": re.compile(r"^ALTER\s+SEQUENCE\s+(\w+\.\w+)", re.IGNORECASE),
            "CREATE INDEX": re.compile(r"^CREATE\s+INDEX\s+(\w+\.\w+)", re.IGNORECASE),
            "CREATE TRIGGER": re.compile(r"^CREATE\s+TRIGGER\s+(\w+\.\w+)", re.IGNORECASE),
            "CREATE PROCEDURE": re.compile(r"^CREATE\s+PROCEDURE\s+(\w+\.\w+)", re.IGNORECASE), # 保留供未來擴充
            "CREATE FUNCTION": re.compile(r"^CREATE\s+FUNCTION\s+(\w+\.\w+)", re.IGNORECASE),
            "CREATE ALIAS": re.compile(r"^CREATE\s+ALIAS\s+(\w+\.\w+)", re.IGNORECASE),
            "CREATE AUDIT POLICY": re.compile(r"^CREATE\s+AUDIT\s+POLICY\s+(\w+\.\w+)", re.IGNORECASE),
            "CREATE WRAPPER": re.compile(r"^CREATE\s+WRAPPER\s+(\w+)", re.IGNORECASE),
            "CREATE USER MAPPING": re.compile(r"^CREATE\s+USER\s+MAPPING\s+FOR\s+(\w+)", re.IGNORECASE),
            "CREATE SERVER": re.compile(r"^CREATE\s+SERVER\s+(\w+)", re.IGNORECASE),
            "CREATE NICKNAME": re.compile(r"^CREATE\s+NICKNAME\s+(\w+\.\w+)", re.IGNORECASE)
        }
        
        # 儲存解析後的物件節點
        self.nodes: Dict[str, Dict[str, Any]] = {}
        # 儲存全域所有合法的物件名稱集合 (用於比對 dependency)
        self.all_object_ids: Set[str] = set()

    def _extract_object_id(self, obj_type: str, first_line: str) -> str:
        """
        利用 Regex 的 Group 1 來精準抓取物件名稱 (例如 SCHEMA.OBJECT_NAME)
        如果抓不到，則返回標準化處理後的安全名稱。
        """
        pattern = self.regex_patterns.get(obj_type)
        if pattern:
            match = pattern.match(first_line.strip())
            if match:
                return match.group(1).upper() # 統一轉大寫，避免大小寫不一致導致比對失敗
        
        # 備用方案：如果 Regex 沒抓到 Group，用最基礎的字串切分
        return "UNKNOWN_OBJECT_" + re.sub(r'\s+', '_', first_line.strip())[:30]

    def parse_with_state_machine(self):
        """
        核心步驟一：利用狀態機（State Machine）逐行掃描，完美保留區塊外觀
        """
        print(f"[*] 開始讀取 {self.input_file} 並執行狀態機解析...")
        
        current_state = "SEARCHING"
        current_type = None
        current_buffer = []
        
        with open(self.input_file, 'r', encoding='utf-8') as f:
            for line in f:
                # 狀態 A：尋找物件宣告的起點行
                if current_state == "SEARCHING":
                    for obj_type, pattern in self.regex_patterns.items():
                        if pattern.match(line.strip()):
                            current_state = "COLLECTING"
                            current_type = obj_type
                            current_buffer.append(line)
                            break # 命中其中一種 Type，跳出迴圈進入收集狀態
                            
                # 狀態 B：收集 DDL 內文，直到遇見結尾符號 @
                elif current_state == "COLLECTING":
                    current_buffer.append(line)
                    
                    # 判斷是否為區塊的結束（精準判斷：去除空白後以 @ 結尾）
                    if line.rstrip().endswith('@'):
                        full_sql = "".join(current_buffer)
                        first_line = current_buffer[0]
                        
                        # 提取並標準化物件 ID
                        obj_id = self._extract_object_id(current_type, first_line)
                        
                        # 特殊處理：ALTER TABLE、CREATE INDEX 等物件若與 TABLE 同名，
                        # 加上後綴後當作獨立節點，避免 Dict Key 重複被覆蓋
                        node_key = obj_id
                        if current_type in ["ALTER TABLE", "CREATE INDEX", "CREATE UNIQUE INDEX", "CREATE TRIGGER"]:
                            node_key = f"{obj_id}::{current_type}::{len(self.nodes)}"

                        self.nodes[node_key] = {
                            "id": obj_id,
                            "type": current_type,
                            "sql": full_sql,
                            "depends_on": set() # 先留空，下一步再分析
                        }
                        
                        self.all_object_ids.add(obj_id)
                        
                        # 重置狀態機
                        current_buffer = []
                        current_type = None
                        current_state = "SEARCHING"
                        
        print(f"[+] 狀態機解析完成，共成功截取 {len(self.nodes)} 個物件區塊。")

    def analyze_dependencies(self):
        """
        核心步驟二：分析每個 DDL 區塊的 SQL 內文，找出依賴關係（depends_on）
        """
        print("[*] 開始動態分析物件相依性（Dependency Chain）...")
        
        for node_key, node_info in self.nodes.items():
            sql_content = node_info["sql"].upper() # 轉大寫進行全文字串比對
            current_id = node_info["id"]
            current_type = node_info["type"]
            
            # 針對需要檢查依賴的特定物件類型（可根據實務調整，目前掃描全物件更安全）
            for other_obj_id in self.all_object_ids:
                # 規則：如果 SQL 內文有出現其他物件名稱，且該名稱不是自己
                if other_obj_id in sql_content:
                    if other_obj_id != current_id:
                        node_info["depends_on"].add(other_obj_id)
                    # 特殊狀況：ALTER TABLE 指回自己時，必須依賴該 TABLE 的 CREATE 節點
                    elif current_type == "ALTER TABLE":
                        node_info["depends_on"].add(other_obj_id)

        print("[+] 相依性分析完成。")

    def sort_and_generate_clp(self):
        """
        核心步驟三：使用拓撲排序，並依序將 DDL 區塊寫入全新的一鍵執行檔
        """
        print("[*] 開始進行拓撲排序（Topological Sort）...")
        ts = TopologicalSorter()
        
        # 建立拓撲圖的映射
        # key 依賴 後面的清單
        for node_key, node_info in self.nodes.items():
            # 由於有些依賴物件可能不在本次 obj.clp 中（例如系統內建表），需過濾
            valid_dependencies = [
                dep for dep in node_info["depends_on"] if dep in self.all_object_ids
            ]
            
            # 關鍵邏輯：如果是 ALTER TABLE 或 INDEX 節點，它必須「依賴」對應 TABLE 的 CREATE 節點
            # 我們強制讓這些衍生屬性排在主體後面
            if "::" in node_key:
                base_table_id = node_info["id"]
                if base_table_id in self.nodes: # 如果主表在 DDL 內
                    valid_dependencies.append(base_table_id)

            ts.add(node_key, *valid_dependencies)
            
        try:
            # 算出完美的線性執行順序
            ordered_node_keys = list(ts.static_order())
            print("[+] 拓撲排序計算成功！未發現循環相依（Deadlock）。")
            
            # 依序寫入新檔案
            print(f"[*] 開始寫入最終排序檔案：{self.output_file} ...")
            with open(self.output_file, 'w', encoding='utf-8') as f:
                f.write("-- ==================================================\n")
                f.write(f"-- DB2 Auto-Sorted DDL Script\n")
                f.write(f"-- Generated Orderly for One-Command Execution\n")
                f.write("-- ==================================================\n\n")
                
                for node_key in ordered_node_keys:
                    # 確保該節點存在於我們解析的資料中
                    if node_key in self.nodes:
                        node = self.nodes[node_key]
                        f.write(f"-- Type: {node['type']} | ID: {node['id']}\n")
                        f.write(node["sql"])
                        f.write("\n\n") # 區塊間保留乾淨空行
                        
            print(f"[======== 恭喜！專案成功完成 ========]")
            print(f"您現在可以直接執行以下指令進行一鍵部署：")
            print(f"db2 -vtf {self.output_file} -z obj_new.log")
            
        except ValueError as e:
            print(f"[-] 錯誤：發現資料庫物件中存在循環相依（Circular Dependency）！")
            print(f"[-] 詳細錯誤訊息：{e}")
            print(f"[-] 請檢查是否有兩張表互相設定 Foreign Key 的情況。")


# =========================================================================
# 程式執行進入點
# =========================================================================
if __name__ == "__main__":
    # 請調整為你前置處理完後的輸入檔名，與預期輸出的新檔名
    INPUT_CLP = "obj.clp"       
    OUTPUT_CLP = "obj_new.clp"   
    
    sorter = DB2DDLSorter(input_file=INPUT_CLP, output_file=OUTPUT_CLP)
    
    # Step 1: 狀態機切分與識別
    sorter.parse_with_state_machine()
    
    # Step 2: 依賴關係動態鏈結
    sorter.analyze_dependencies()
    
    # Step 3: 拓撲排序並生成終極 clp 檔
    sorter.sort_and_generate_clp()