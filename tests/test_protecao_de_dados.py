# -*- coding: utf-8 -*-
"""Regressões de perda de dados: gravação de OS, pátio, controle fiscal, índice e configuração."""
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

import openpyxl

import cache
import config
import excel_writer
import parser
import server


def _os_data(visit="1", **extra):
    return {"client_name": "Cliente Teste", "car_plate": "TST1A23", "car_model": "Gol",
            "car_color": "Azul", "visit_num": visit, **extra}


def _item(desc="Item", qty=1, price=10.0):
    return {"description": desc, "quantity": qty, "unit_price": price}


class _Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="mecatronicar_dados_")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.db = os.path.join(self.dir, "cache.db")
        cache.init_db(self.db)

    def save(self, *args, **kwargs):
        res = excel_writer.save_os_spreadsheet(_os_data(*args, **kwargs), folder_path=self.dir, db_path=self.db)
        return res["file_path"]


class TestGravacaoDaPlanilha(_Base):
    def test_itens_acima_do_limite_sao_recusados_sem_gravar(self):
        for campo, limite in (("pecas_items", 14), ("servicos_items", 4)):
            with self.assertRaisesRegex(ValueError, f"no máximo {limite}"):
                self.save(**{campo: [_item() for _ in range(limite + 1)]})
        self.assertEqual([f for f in os.listdir(self.dir) if f.endswith(".xlsx")], [])
        parsed = parser.parse_file(self.save(pecas_items=[_item() for _ in range(14)],
                                             servicos_items=[_item() for _ in range(4)]))
        self.assertEqual((len(parsed["pecas_items"]), len(parsed["servicos_items"])), (14, 4))

    def test_os_nova_nao_sobrescreve_visita_existente(self):
        path = self.save(complaint="primeira")
        with self.assertRaisesRegex(ValueError, "Já existe"):
            self.save(complaint="segunda")
        self.assertEqual(parser.parse_file(path)["complaint"], "primeira")
        excel_writer.save_os_spreadsheet(_os_data(complaint="editada"), filepath=path, db_path=self.db)
        self.assertEqual(parser.parse_file(path)["complaint"], "editada")

    def test_falha_no_meio_da_gravacao_preserva_a_planilha(self):
        path = self.save(complaint="original")
        with open(path, "rb") as f:
            before = f.read()
        with mock.patch.object(excel_writer.openpyxl_ws_writer, "write_cell", side_effect=OSError("disco cheio")):
            with self.assertRaises(OSError):
                excel_writer.save_os_spreadsheet(_os_data(complaint="nova"), filepath=path, db_path=self.db)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual([f for f in os.listdir(self.dir) if f.startswith("~$")], [])

    def test_editar_mantem_o_valor_das_formulas_das_outras_abas(self):
        path = self.save(pecas_items=[_item(price=20.0)])
        wb = openpyxl.load_workbook(path)
        extra = wb.create_sheet("Extra")
        extra["A30"] = 5
        extra["I30"] = "=A30*3"   # mesma coordenada de um total da Plan1
        extra["B1"] = '="a"&"b"'
        excel_writer.save_workbook_with_cached_formulas(
            wb, path, {"I30": 20.0}, {("Extra", "I30"): 15, ("Extra", "B1"): "ab"})
        excel_writer.save_os_spreadsheet(_os_data(pecas_items=[_item(price=30.0)]), filepath=path, db_path=self.db)

        values = openpyxl.load_workbook(path, data_only=True)
        self.assertEqual(values["Plan1"]["I30"].value, 30)
        self.assertEqual(values["Extra"]["I30"].value, 15)
        self.assertEqual(values["Extra"]["B1"].value, "ab")
        self.assertEqual(openpyxl.load_workbook(path)["Extra"]["I30"].value, "=A30*3")

    def test_gravacoes_simultaneas_nao_trocam_valores(self):
        original = excel_writer.openpyxl_ws_writer.write_cell
        errors = []

        def work(n):
            try:
                self.save(str(n), pecas_items=[_item(price=float(n)) for _ in range(14)])
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=work, args=(n,)) for n in range(1, 7)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertIs(excel_writer.openpyxl_ws_writer.write_cell, original)
        for name in os.listdir(self.dir):
            if name.endswith(".xlsx"):
                parsed = parser.parse_file(os.path.join(self.dir, name))
                self.assertEqual(parser.parse_currency_float(parsed["total"]), 14.0 * int(parsed["visit_num"]))

    def test_quantidade_com_virgula(self):
        parsed = parser.parse_file(self.save(pecas_items=[_item(qty="1,5", price=10)]))
        self.assertEqual(parser.parse_currency_float(parsed["total"]), 15.0)

    def test_xls_antigo_tem_mensagem_clara(self):
        with self.assertRaisesRegex(ValueError, "xls"):
            excel_writer.save_os_spreadsheet(_os_data(), filepath=os.path.join(self.dir, "a.xls"), db_path=self.db)


class TestPatioEFiscal(_Base):
    def test_carro_sem_planilha_guarda_o_que_foi_digitado(self):
        car = cache.save_patio_car({
            "plate": "TST1A23", "client_name": "Fulano", "car_model": "Uno", "car_color": "Verde",
            "status": "Liberado Terceiro", "authorized_name": "Beltrano", "authorized_doc": "1",
            "authorized_phone": "13 90000-0000"}, self.db)
        listed = cache.list_patio_status(db_path=self.db)[0]
        for row in (car, listed):
            self.assertEqual((row["client_name"], row["car_model"], row["car_color"], row["authorized_phone"]),
                             ("Fulano", "Uno", "Verde", "13 90000-0000"))
        # Vinculada a planilha, valem os dados dela; mudar só o status não apaga nada.
        cache.save_patio_car({"id": car["id"], "file_path": self.save()}, self.db)
        cache.update_patio_car_status(car["id"], "Em Execução", db_path=self.db)
        for row in (cache.get_patio_status(id=car["id"], db_path=self.db), cache.list_patio_status(db_path=self.db)[0]):
            self.assertEqual((row["client_name"], row["car_model"]), ("Cliente Teste", "Gol"))
            self.assertEqual(row["authorized_phone"], "13 90000-0000")

    def test_banco_antigo_ganha_as_colunas_novas(self):
        old = os.path.join(self.dir, "antigo.db")
        conn = sqlite3.connect(old)
        conn.execute("CREATE TABLE patio_status (id INTEGER PRIMARY KEY AUTOINCREMENT, file_path TEXT, plate TEXT,"
                     " plate_clean TEXT, status TEXT, mechanic_name TEXT, third_party_name TEXT, third_party_doc TEXT,"
                     " updated_at TEXT, notes TEXT)")
        conn.execute("INSERT INTO patio_status (plate, plate_clean, status, notes) VALUES ('TST-1A23','TST1A23','Entregue','obs')")
        conn.commit()
        conn.close()
        row = cache.list_patio_status(db_path=old)[0]
        self.assertEqual((row["plate_clean"], row["notes"], row["authorized_phone"]), ("TST1A23", "obs", ""))

    def test_emitir_uma_nota_nao_zera_o_valor_da_outra(self):
        key = {"plate_clean": "TST1A23", "visit_num": "1", "db_path": self.db}
        cache.update_nf_control(nfse_value=350.0, nfe_value=90.0, **key)
        nf = cache.update_nf_control(status_servico="emitida", valor_servico=360.0, **key)
        self.assertEqual((nf["nfse_value"], nf["nfe_value"], nf["valor_pecas"]), (360.0, 90.0, 90.0))
        nf = cache.update_nf_control(nfe_value=0, **key)
        self.assertEqual((nf["nfse_value"], nf["nfe_value"]), (360.0, 0.0))

    def test_carros_de_demonstracao_so_na_instalacao_nova(self):
        with mock.patch.object(cache, "get_db_path", lambda base_dir=None: self.db):
            client = server.app.test_client()
            with mock.patch.object(config, "load_config", lambda base_dir=None: {"spreadsheet_folder": self.dir}):
                self.assertEqual(client.get("/api/patio").get_json()["total"], 0)
                self.assertEqual(client.get("/api/agenda").get_json()["total"], 0)
            with mock.patch.object(config, "load_config", lambda base_dir=None: {}):
                self.assertGreater(client.get("/api/patio").get_json()["total"], 0)


class TestIndiceEConfiguracao(_Base):
    def test_pasta_ilegivel_nao_remove_planilhas_do_indice(self):
        sub = os.path.join(self.dir, "2025")
        os.makedirs(sub)
        shutil.move(self.save(), sub)
        cache.scan_and_index_folder(self.dir, self.db)
        self.assertEqual(cache.get_stats(self.db)["total_files"], 1)

        real_scandir = os.scandir

        def scandir(path):
            if path == sub:
                raise PermissionError("rede fora do ar")
            return real_scandir(path)

        with mock.patch.object(cache.os, "scandir", scandir):
            self.assertEqual(cache.scan_and_index_folder(self.dir, self.db)["removed"], 0)
        self.assertEqual(cache.get_stats(self.db)["total_files"], 1)

        shutil.rmtree(sub)
        self.assertEqual(cache.scan_and_index_folder(self.dir, self.db)["removed"], 1)

    def test_config_corrompido_fica_guardado(self):
        path = os.path.join(self.dir, "config.json")
        broken = '{"spreadsheet_folder": "D:/planilhas'
        with open(path, "w", encoding="utf-8") as f:
            f.write(broken)
        self.assertTrue(config.save_config(config.load_config(self.dir), self.dir))
        with open(path + ".invalido", encoding="utf-8") as f:
            self.assertEqual(f.read(), broken)

    def test_falha_ao_gravar_config_mantem_o_anterior(self):
        self.assertTrue(config.save_config({"spreadsheet_folder": "D:/planilhas"}, self.dir))
        self.assertFalse(config.save_config({"spreadsheet_folder": object()}, self.dir))
        with open(os.path.join(self.dir, "config.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"spreadsheet_folder": "D:/planilhas"})


class TestTotaisDasMetricas(unittest.TestCase):
    def test_item_sem_total_usa_quantidade_com_virgula(self):
        self.assertEqual(cache._items_total([
            {"quantity": "1,50", "unit_price": "R$ 10,00"},
            {"quantity": "", "unit_price": "R$ 5,00"},
            {"quantity": "1 jogo", "unit_price": "R$ 7,00"},
            {"quantity": "3", "unit_price": "R$ 1,00", "total_price": "R$ 2,00"},
        ]), 29.0)


class TestLeituraDaFicha(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def ficha(self, *abas):
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        for nome in abas:
            ws = wb.create_sheet(nome)
            ws["A1"] = "Observação " + nome
            if nome == "Plan1":
                ws["A7"], ws["B7"] = "Nome:", "Cliente Teste"
                ws["A28"], ws["A29"], ws["G29"], ws["H29"] = "Peças", "Filtro", 2, 10.5
        path = os.path.join(self.tmp.name, "TST1A23 - 1 - Cliente Teste - Gol - Azul.xlsx")
        wb.save(path)
        return path

    def test_abas_extras_quando_a_ficha_nao_e_a_primeira(self):
        d = parser.parse_file(self.ficha("Notas", "Plan1", "Fotos"))
        self.assertEqual(d["active_sheet"], "Plan1")
        self.assertEqual([a["sheet_name"] for a in d["extra_sheets_data"]], ["Notas", "Fotos"])
        self.assertEqual(d["pecas_items"][0]["total_price"], "R$ 21,00")

    def test_aba_extra_com_erro_nao_derruba_a_ficha_e_vai_para_o_log(self):
        path = self.ficha("Plan1", "Notas")
        with mock.patch.object(parser, "_parse_extra_sheet", side_effect=RuntimeError("falha")), \
                self.assertLogs("mecatronicar.parser", "ERROR"):
            d = parser.parse_file(path)
        self.assertEqual(d["client_name"], "Cliente Teste")
        self.assertEqual(d["extra_sheets_data"], [])


if __name__ == "__main__":
    unittest.main()
