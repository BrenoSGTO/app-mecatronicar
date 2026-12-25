# -*- coding: utf-8 -*-
import os
import json
import logging
import shutil
import threading

CONFIG_FILE = "config.json"

log = logging.getLogger("mecatronicar.config")

# O servidor atende em várias threads: leitura e gravação não podem se cruzar.
_lock = threading.Lock()

def get_config_path(base_dir=None):
    if base_dir:
        return os.path.join(base_dir, CONFIG_FILE)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), CONFIG_FILE)

def load_config(base_dir=None):
    cpath = get_config_path(base_dir)
    default_sample_dir = r"C:\Users\breno\Documents\Projetos\APP Oficina\planilhas_exemplo"
    default_config = {
        "spreadsheet_folder": default_sample_dir if os.path.exists(default_sample_dir) else "",
        "theme": "light",
        "sort_order": "desc",
        "ui_zoom": 100,
        # Agenda, Copiloto Fiscal e Analytics ainda em validação: só aparecem com
        # "modulos_em_teste": true no config.json desta máquina.
        "modulos_em_teste": False
    }
    
    if os.path.exists(cpath):
        try:
            with _lock, open(cpath, "r", encoding="utf-8") as f:
                default_config.update(json.load(f))
        except (OSError, ValueError, TypeError) as e:
            log.error("config.json ilegível, usando os valores padrão: %s", e)
            if not isinstance(e, OSError):
                # O próximo save_config gravaria os padrões por cima (perdendo a pasta das
                # planilhas); guarda uma cópia para dar para recuperar.
                try:
                    shutil.copy2(cpath, cpath + ".invalido")
                except OSError as copy_error:
                    log.error("Não foi possível guardar a cópia do config.json: %s", copy_error)
            
    return default_config

def save_config(config_dict, base_dir=None):
    cpath = get_config_path(base_dir)
    tmp_path = cpath + ".tmp"
    try:
        # Grava ao lado e troca no fim: uma queda no meio não deixa o arquivo pela metade.
        with _lock:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(config_dict, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, cpath)
        return True
    except Exception as e:
        log.error("Erro salvando config.json: %s", e)
        return False
