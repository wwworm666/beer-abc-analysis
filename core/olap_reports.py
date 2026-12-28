import math
import os
import requests
import json
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from core.iiko_api import IikoAPI, response_failed

# Верхние группы номенклатуры iiko, по которым фильтруются отчёты. Фильтр идёт
# по ИМЕНИ группы: если её переименуют в iiko, запрос молча вернёт пусто — поэтому
# литерал живёт здесь один раз, а не рассыпан по построителям.
TOP_PARENT_DRAFT = "Напитки Розлив"
TOP_PARENT_BOTTLES = "Напитки Фасовка"
# Кухня — строго группа «ЕДА», как на дашборде (core/dashboard_analysis.py).
TOP_PARENT_KITCHEN = "ЕДА"


def _checked_olap(data, *fields):
    """Отчёты с группировкой по AuthUser. Пустой список допустим, потеря поля — нет."""
    if not isinstance(data, dict) or response_failed(data) or not isinstance(data.get('data'), list):
        raise ValueError('Неполный ответ OLAP')
    required = {'AuthUser', *fields}
    numbers = required & {'DishAmountInt', 'DishDiscountSumInt', 'UniqOrderId.OrdersCount',
                          'OrderNum', 'DiscountSum', 'ProductCostBase.ProductCost', 'ProductCostBase.MarkUp'}
    for row in data['data']:
        if not isinstance(row, dict) or not required.issubset(row):
            raise ValueError('Неполная строка OLAP')
        for key in numbers:
            value = row[key]
            # У позиции без себестоимости может не быть наценки.
            if value is None and key in ('ProductCostBase.MarkUp', 'ProductCostBase.ProductCost'):
                continue
            if isinstance(value, bool) or not math.isfinite(float(value)):
                raise ValueError('Некорректный показатель OLAP')
    return data


class OlapReports:
    """Класс для работы с OLAP отчетами iiko"""
    
    def __init__(self):
        self.api = IikoAPI()
        self.token = None
    
    def connect(self):
        """Подключиться к API и получить токен"""
        if self.api.authenticate():
            self.token = self.api.token
            return True
        return False
    
    def disconnect(self):
        """Отключиться и освободить токен"""
        self.api.logout()

    @staticmethod
    def _alias_auth_to_waiter(data):
        """Переименовать ключ AuthUser -> WaiterName в строках OLAP-ответа.

        Идентичность сотрудника во всех отчётах считается по AuthUser ("Авторизовал",
        кто пробил чек) — единый ключ для согласованных метрик (аудит OLAP #11).
        Downstream-код и фронтенд исторически читают ключ WaiterName, поэтому на
        границе геттера значение AuthUser выставляется под именем WaiterName — это
        избавляет от правок всех потребителей.
        """
        if not data or not isinstance(data, dict):
            return data
        for row in data.get('data', []) or []:
            if isinstance(row, dict) and 'AuthUser' in row:
                row['WaiterName'] = row.pop('AuthUser')
        return data

    def get_store_balances(self, timestamp=None):
        """
        Получить остатки товаров на складах (iiko API v2)

        timestamp: дата-время в формате 'YYYY-MM-DDTHH:MM:SS' (если None, то текущее время)

        Возвращает список остатков: [{store, product, amount, sum}, ...]
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        # Если timestamp не указан, используем текущее время в timezone Europe/Moscow
        if not timestamp:
            # Используем московское время (UTC+3)
            moscow_tz = ZoneInfo("Europe/Moscow")
            timestamp = datetime.now(moscow_tz).strftime("%Y-%m-%dT%H:%M:%S")

        print(f"\n[BALANCE] Zaprashivayu ostatki na skladakh...")
        print(f"   Timestamp: {timestamp}")

        url = f"{self.api.base_url}/v2/reports/balance/stores"
        params = {
            "key": self.token,
            "timestamp": timestamp
        }

        try:
            response = requests.get(url, params=params, timeout=60)

            if response.status_code == 200:
                print("[OK] Ostatki uspeshno polucheny!")
                balances = response.json()
                print(f"[OK] Polucheno zapisey: {len(balances)}")
                return balances
            else:
                print(f"[ERROR] Oshibka polucheniya ostatkov: {response.status_code}")
                print(f"   Otvet servera: {response.text[:200]}")
                return None

        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    def get_nomenclature(self):
        """
        Получить номенклатуру товаров с полной информацией.
        Сначала пробует быстрый OLAP TRANSACTIONS, затем /products XML.

        Возвращает словарь: {product_guid: {name, type, category, mainUnit, parentId}}
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        # Способ 1: OLAP TRANSACTIONS (быстрый, JSON, ~2-10 сек)
        nomenclature = self._get_nomenclature_via_olap()
        if nomenclature:
            return nomenclature

        # Способ 2: /products XML (медленный, часто таймаутит)
        print("[NOMENCLATURE] OLAP failed, trying /products XML...")
        return self._get_nomenclature_via_xml()

    def get_nomenclature_olap_only(self):
        """Номенклатура только через OLAP TRANSACTIONS, без XML-fallback.

        Для страниц остатков полный список товаров берётся из локального XML
        (core/nomenclature_xml.py), а OLAP нужен ради свежих категорий и
        parentId в виде имени верхней группы. None — если OLAP не ответил.
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None
        return self._get_nomenclature_via_olap()

    def _get_nomenclature_via_olap(self):
        """
        Получить номенклатуру через OLAP TRANSACTIONS.
        Возвращает только товары с операциями за последние 90 дней.
        """
        print(f"\n[NOMENCLATURE] Getting nomenclature via OLAP TRANSACTIONS...")

        date_to = datetime.now().strftime('%Y-%m-%d')
        date_from = (datetime.now() - timedelta(days=30)).strftime('%Y-%m-%d')

        request_body = {
            'reportType': 'TRANSACTIONS',
            'groupByRowFields': [
                'Product.Id',
                'Product.Name',
                'Product.Type',
                'Product.MeasureUnit',
                'Product.Category',
                'Product.TopParent',
            ],
            'groupByColFields': [],
            'aggregateFields': ['Amount'],
            'filters': {
                'DateTime.DateTyped': {
                    'filterType': 'DateRange',
                    'periodType': 'CUSTOM',
                    'from': date_from,
                    'to': date_to
                }
            }
        }

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}

        try:
            response = requests.post(
                url, params=params, json=request_body,
                headers={"Content-Type": "application/json"},
                timeout=60
            )

            if response.status_code == 200:
                data = response.json()
                rows = data.get('data', [])
                print(f"[OK] OLAP returned {len(rows)} rows")

                nomenclature = {}
                for row in rows:
                    product_id = row.get('Product.Id')
                    if not product_id:
                        continue

                    nomenclature[product_id] = {
                        'name': row.get('Product.Name'),
                        'type': row.get('Product.Type'),
                        'category': row.get('Product.Category'),
                        'mainUnit': row.get('Product.MeasureUnit'),
                        'parentId': row.get('Product.TopParent'),
                    }

                print(f"[OK] OLAP nomenclature: {len(nomenclature)} unique products")
                return nomenclature if nomenclature else None
            else:
                print(f"[ERROR] OLAP nomenclature failed: {response.status_code}")
                print(f"   Response: {response.text[:200]}")
                return None

        except Exception as e:
            print(f"[ERROR] OLAP nomenclature error: {e}")
            return None

    def _get_nomenclature_via_xml(self):
        """Получить полную номенклатуру через /products XML (медленный fallback)"""
        print(f"\n[NOMENCLATURE] Zaprashivayu nomenklaturu tovarov (/products XML)...")

        url = f"{self.api.base_url}/products"
        params = {"key": self.token}

        try:
            # gunicorn --timeout 120: уменьшаем с 300 до 100 чтобы worker не убили
            # до того как мы успеем обработать ответ. На warm cache этот путь не
            # вызывается (см. extensions.get_cached_nomenclature).
            response = requests.get(url, params=params, timeout=100)

            if response.status_code == 200:
                print("[OK] Nomenklatura uspeshno poluchena!")

                root = ET.fromstring(response.text)

                nomenclature = {}
                for product_el in root.findall('productDto'):
                    product_id = product_el.find('id')

                    if product_id is not None:
                        product_info = {
                            'name': product_el.find('name').text if product_el.find('name') is not None else None,
                            'type': product_el.find('productType').text if product_el.find('productType') is not None else None,
                            'category': product_el.find('productCategory').text if product_el.find('productCategory') is not None else None,
                            'mainUnit': product_el.find('mainUnit').text if product_el.find('mainUnit') is not None else None,
                            'parentId': product_el.find('parentId').text if product_el.find('parentId') is not None else None,
                        }
                        nomenclature[product_id.text] = product_info

                print(f"[OK] Rasparsen XML: {len(nomenclature)} tovarov")
                return nomenclature
            else:
                print(f"[ERROR] Oshibka polucheniya nomenklatury: {response.status_code}")
                print(f"   Otvet servera: {response.text[:200]}")
                return None

        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    def get_products_in_group(self, parent_group_id, nomenclature=None):
        """
        Рекурсивно получить все товары, входящие в указанную группу

        Args:
            parent_group_id: ID родительской группы
            nomenclature: словарь с номенклатурой (если None, получит автоматически)

        Returns:
            set с ID всех товаров в этой группе и подгруппах
        """
        if nomenclature is None:
            nomenclature = self.get_nomenclature()
            if not nomenclature:
                return set()

        result_ids = set()

        # Проходим по всем товарам и ищем те, у которых parentId = parent_group_id
        for product_id, product_info in nomenclature.items():
            if product_info.get('parentId') == parent_group_id:
                # Если у этого товара есть тип (это реальный товар, а не группа)
                if product_info.get('type'):
                    result_ids.add(product_id)
                else:
                    # Это подгруппа, рекурсивно получаем товары из нее
                    child_ids = self.get_products_in_group(product_id, nomenclature)
                    result_ids.update(child_ids)

        return result_ids

    def get_packaging_sales_report(self, date_from, date_to, bar_name=None):
        """Продажи фасовки С DishId — для страницы /packaging.

        Тот же отчёт, что get_beer_sales_report, плюс DishId в группировке:
        по нему проводки склада (Product.Id) связываются с позициями таблицы
        без сопоставления по названиям (core/packaging_losses.py). Если у одного
        названия окажется два GUID (пересозданная карточка), строки разойдутся
        по DishId — PackagingAnalysis складывает их обратно по названию и
        хранит все GUID позиции в DishIds.

        С 2026-09-26 запрос облегчён и идёт через _post_olap_interactive, как у
        розлива: агрегаты только те три, что читает core/packaging_analysis.py
        (UniqOrderId, DiscountSum, OneItem и MarkUp не использовались, а
        UniqOrderId — счёт уникальных заказов, самый дорогой агрегат для iiko), и
        две попытки с таймаутом под бюджет gunicorn вместо одной на 30 с.
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None
        request_body = self._build_olap_request(date_from, date_to, bar_name,
                                                include_dish_id=True, lean=True)
        return self._post_olap_interactive(request_body, 'Prodazhi fasovki')

    def get_kitchen_page_sales_report(self, date_from, date_to, bar_name=None):
        """Продажи кухни (группа «ЕДА») — для страницы /kitchen.

        Не путать с get_kitchen_sales_report ниже: тот (для отладочных скриптов
        дашборда) тянет «ЕДА» вместе с «Прочим» и без групп блюд.

        Тот же облегчённый отчёт, что у фасовки (get_packaging_sales_report), с
        двумя отличиями в группировке:
        - DishGroup.SecondParent рядом с ThirdParent: у блюд кухни дерево мельче,
          чем у пива, и категория — самая глубокая заполненная группа
          (core/kitchen_analysis.py);
        - DishType вместо DishForeignName (страны у еды нет): по нему соусы-
          модификаторы, которые отдают к блюдам бесплатно, отделяются от позиций
          (решение владельца 2026-09-27).
        DishId — для связки с проводками склада, как у фасовки.
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None
        request_body = {
            "reportType": "SALES",
            "groupByRowFields": [
                "Store.Name",
                "DishName",
                "DishGroup.SecondParent",
                "DishGroup.ThirdParent",
                "DishType",
                "OpenDate.Typed",
                "DishId",
            ],
            "groupByColFields": [],
            "aggregateFields": [
                "DishAmountInt",
                "DishDiscountSumInt",
                "ProductCostBase.ProductCost",
            ],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DishGroup.TopParent": {
                    "filterType": "IncludeValues",
                    "values": [TOP_PARENT_KITCHEN]
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }
        if bar_name:
            request_body["filters"]["Store.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }
        return self._post_olap_interactive(request_body, 'Prodazhi kuhni')

    def get_beer_sales_report(self, date_from, date_to, bar_name=None, include_dish_id=False):
        """
        Получить OLAP отчет по продажам пива

        date_from: дата начала (строка 'YYYY-MM-DD')
        date_to: дата окончания (строка 'YYYY-MM-DD')
        bar_name: название бара (если None, то все бары)
        include_dish_id: добавить DishId в группировку (нужен только /packaging)
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu OLAP otchet po prodazham piva...")
        print(f"   Period: {date_from} - {date_to}")
        if bar_name:
            print(f"   Bar: {bar_name}")
        else:
            print(f"   Bar: VSE")

        # Формируем JSON запрос для OLAP v2
        request_body = self._build_olap_request(date_from, date_to, bar_name,
                                                include_dish_id=include_dish_id)

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(
                url,
                params=params,
                json=request_body,
                headers=headers,
                timeout=30
            )

            if response.status_code == 200:
                print("[OK] Otchet uspeshno poluchen!")
                return response.json()
            else:
                print(f"[ERROR] Oshibka polucheniya otcheta: {response.status_code}")
                print(f"   Otvet servera: {response.text}")
                return None

        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    def get_draft_sales_report(self, date_from, date_to, bar_name=None):
        """
        Получить OLAP отчет по продажам разливного пива

        date_from: дата начала (строка 'YYYY-MM-DD')
        date_to: дата окончания (строка 'YYYY-MM-DD')
        bar_name: название бара (если None, то все бары)
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu OLAP otchet po razlivnomu pivu...")
        print(f"   Period: {date_from} - {date_to}")
        if bar_name:
            print(f"   Bar: {bar_name}")
        else:
            print(f"   Bar: VSE")

        # Формируем JSON запрос для OLAP v2 (разливное)
        request_body = self._build_olap_request(date_from, date_to, bar_name, draft=True)

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(
                url,
                params=params,
                json=request_body,
                headers=headers,
                timeout=30
            )

            if response.status_code == 200:
                print("[OK] Otchet po razlivnomu uspeshno poluchen!")
                return response.json()
            else:
                print(f"[ERROR] Oshibka polucheniya otcheta: {response.status_code}")
                print(f"   Otvet servera: {response.text}")
                return None

        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    def get_draft_sales_by_waiter_report(self, date_from, date_to, bar_name=None):
        """
        Получить OLAP отчет по продажам разливного пива с информацией об официантах

        date_from: дата начала (строка 'YYYY-MM-DD')
        date_to: дата окончания (строка 'YYYY-MM-DD')
        bar_name: название бара (если None, то все бары)
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu OLAP otchet po razlivnomu pivu s oficiantami...")
        print(f"   Period: {date_from} - {date_to}")
        if bar_name:
            print(f"   Bar: {bar_name}")
        else:
            print(f"   Bar: VSE")

        # Формируем JSON запрос для OLAP v2 (разливное + официанты)
        request_body = self._build_olap_request(date_from, date_to, bar_name, draft=True, include_waiter=True)

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(
                url,
                params=params,
                json=request_body,
                headers=headers,
                timeout=30
            )

            if response.status_code == 200:
                print("[OK] Otchet po razlivnomu s oficiiantami uspeshno poluchen!")
                return self._alias_auth_to_waiter(_checked_olap(
                    response.json(), 'DishDiscountSumInt', 'DishAmountInt', 'ProductCostBase.ProductCost'))
            else:
                print(f"[ERROR] Oshibka polucheniya otcheta: {response.status_code}")
                print(f"   Otvet servera: {response.text}")
                return None

        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    # Бюджет интерактивного запроса: gunicorn --timeout 120 на всю страницу, внутри
    # неё авторизация плюс два OLAP-запроса. connect 10 с, а не 5: до iiko
    # периодически теряется связь и TLS-рукопожатие не успевает (замер 2026-08-13 —
    # два рукопожатия по 90 мс, третье висит 30 с). Отсюда же вторая попытка:
    # без неё страница падала бы примерно в каждом третьем заходе.
    INTERACTIVE_OLAP_TIMEOUT = (10, 25)
    INTERACTIVE_OLAP_ATTEMPTS = 2

    def _post_olap_interactive(self, request_body, tag):
        """POST /v2/reports/olap для запроса, которого ждёт пользователь.

        Отличается от _post_olap_with_retries (тот для фонового синка, read 90 с):
        здесь укладываемся в бюджет gunicorn, поэтому таймаут короче, а попыток две.
        Возвращает разобранный JSON ответа целиком или None.
        """
        url = f"{self.api.base_url}/v2/reports/olap"
        for attempt in range(1, self.INTERACTIVE_OLAP_ATTEMPTS + 1):
            started = time.time()
            try:
                response = requests.post(
                    url,
                    params={"key": self.token},
                    json=request_body,
                    headers={"Content-Type": "application/json"},
                    timeout=self.INTERACTIVE_OLAP_TIMEOUT
                )
            except (requests.exceptions.ReadTimeout,
                    requests.exceptions.ConnectTimeout,
                    requests.exceptions.ConnectionError) as e:
                print(f"[WARN] {tag}: setevoy sboy (popitka {attempt}/"
                      f"{self.INTERACTIVE_OLAP_ATTEMPTS}): {e}")
                if attempt < self.INTERACTIVE_OLAP_ATTEMPTS:
                    time.sleep(1.5)
                    continue
                print(f"[ERROR] {tag}: sboy posle {self.INTERACTIVE_OLAP_ATTEMPTS} popytok")
                return None
            except Exception as e:
                print(f"[ERROR] {tag}: {e}")
                return None

            if response.status_code == 200:
                try:
                    data = response.json()
                except Exception as e:
                    print(f"[ERROR] {tag}: ne razobran JSON: {e}")
                    return None
                print(f"[OK] {tag}: {len(data.get('data', []))} strok za "
                      f"{time.time() - started:.1f} s")
                return data

            # HTTP-ошибка не транзиентна (неверное поле, истёкший токен) — не ретраим.
            print(f"[ERROR] {tag}: HTTP {response.status_code}: {response.text[:300]}")
            return None
        return None

    def get_draft_sales_by_dish(self, date_from, date_to, bar_name=None):
        """Продажи разливного с DishId и автором — денежная половина страницы /draft.

        Отличия от get_draft_sales_report (который трогать нельзя, на нём висят
        месячный отчёт и старый эндпоинт):
        - в группировке есть DishId, чтобы связывать блюдо с кегом по GUID;
        - есть AuthUser — разрез «по барменам» на той же странице;
        - есть DishGroup.ThirdParent: стиль блюда, из которого страница строит
          категорию кега (с 2026-09-21; до этого поля не было — «на странице не
          нужны»). Строк не добавляет: у блюда ровно один третий уровень;
        - нет DishForeignName — страна на странице не показывается;
        - агрегаты только те, что реально используются (без UniqOrderId, DiscountSum,
          ProductCostBase.OneItem и MarkUp: наценка считается от сумм, а не средним
          по строкам, см. docs/draft.md).

        AuthUser («Авторизовал», кто пробил позицию) — единый ключ сотрудника во всех
        отчётах проекта (аудит OLAP #11). В отличие от get_draft_sales_by_waiter_report
        здесь поле НЕ переименовывается в WaiterName: consumer у запроса один
        (core/draft_kegs.py), и честное имя поля важнее совместимости.

        OpenDate.Typed в группировке НЕТ намеренно: деньги нигде не разбиваются по дням
        (недельные корзины XYZ приходят из проводок), а день умножал число строк на длину
        периода. Фильтр периода при этом никуда не делся, суммы те же.

        Фильтр NOT_DELETED здесь правильный: у удалённых позиций нет выручки, а их
        литры приходят отдельно — актами списания в get_draft_writeoff_report.

        date_to ЭКСКЛЮЗИВНО (конвенция OpenDate.Typed).
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu prodazhi razlivnogo s DishId i AuthUser...")
        print(f"   Period: {date_from} - {date_to} (to exclusive)")
        print(f"   Bar: {bar_name if bar_name else 'VSE'}")

        request_body = {
            "reportType": "SALES",
            "buildSummary": "false",
            "groupByRowFields": ["Store.Name", "AuthUser", "DishId", "DishName",
                                 "DishGroup.ThirdParent"],
            "groupByColFields": [],
            "aggregateFields": [
                "DishAmountInt",
                "DishDiscountSumInt",
                "ProductCostBase.ProductCost",
            ],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DishGroup.TopParent": {
                    "filterType": "IncludeValues",
                    "values": ["Напитки Розлив"]
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        if bar_name:
            request_body["filters"]["Store.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }

        return self._post_olap_interactive(request_body, 'Prodazhi razlivnogo')

    def get_draft_writeoff_report(self, date_from, date_to, bar_name=None):
        """Движение кегов разливного в ЛИТРАХ — OLAP по проводкам (TRANSACTIONS).

        Это первичный источник литров для страницы /draft: iiko сам списывает кег по
        техкарте при продаже, поэтому объём порции здесь уже применён — парсить «(0,5)»
        из названия блюда не нужно. Сверено на живых данных 2026-08-13: неделя
        04-10.08 дала 755,61 л и по проводкам, и по названиям, совпадение по каждому
        бару; на 3,5 месяцах расхождение 0,019% (docs/draft.md).

        Одна строка ответа = склад x кег x учётный день x тип проводки. Смысл типов:
        - SESSION_WRITEOFF     — продано через кассу (то, что раньше считалось из названий);
        - WRITEOFF             — акты списания (равно объёму позиций «удалено со списанием»);
        - INVENTORY_CORRECTION — расхождения инвентаризаций (недостача в Out, излишки в In);
        - INVOICE              — приход по накладным (в In);
        - TRANSFER             — перемещения между барами (и в In, и в Out).

        Склад берётся из Account.Name, а НЕ из Store: iiko прямо рекомендует Account.Name
        как быстрое и однозначное поле, Store — «первый попавшийся склад проводки»
        (docs/iiko-api/olap-otchety-v1.md, блок про StartBalanceOptimizable).

        Product.Id в группировке нужен, чтобы связка «блюдо -> кег» шла по GUID через
        техкарты (get_dish_ingredient_map), без сопоставления по названиям.

        date_from: 'YYYY-MM-DD' включительно
        date_to:   'YYYY-MM-DD' ЭКСКЛЮЗИВНО (та же конвенция, что у OpenDate.Typed:
                   вызывающая сторона добавляет +1 день к последнему дню периода)
        bar_name:  название бара или None для всех
        """
        return self._transactions_report(date_from, date_to, bar_name,
                                         TOP_PARENT_DRAFT, 'kegam razlivnogo',
                                         'Provodki po kegam')

    def get_packaging_writeoff_report(self, date_from, date_to, bar_name=None):
        """Движение товаров фасовки в ШТУКАХ — OLAP по проводкам (TRANSACTIONS).

        Тот же отчёт, что get_draft_writeoff_report, с фильтром по группе
        «Напитки Фасовка». Товар фасовки продаётся сам (это GOODS, не блюдо с
        техкартой), поэтому SESSION_WRITEOFF по нему — ровно проданные бутылки,
        а Product.Id совпадает с DishId в отчёте по продажам. Источник баланса и
        потерь на странице /packaging (core/packaging_losses.py).

        Даты — как у розлива: from включительно, to ЭКСКЛЮЗИВНО.
        """
        return self._transactions_report(date_from, date_to, bar_name,
                                         TOP_PARENT_BOTTLES, 'tovaram fasovki',
                                         'Provodki po fasovke', by_day=False)

    def get_kitchen_writeoff_report(self, date_from, date_to, bar_name=None):
        """Движение продуктов кухни В РУБЛЯХ — OLAP по проводкам (TRANSACTIONS).

        Тот же отчёт, что у фасовки, с фильтром по группе «ЕДА» и суммами прихода
        и расхода. На складе кухни лежат и товары, которые продаются как есть
        (орехи, джерки), и ингредиенты блюд в кг, штуках и литрах: складывать их
        можно только в деньгах, поэтому баланс и потери кухни считаются по
        Sum.Outgoing / Sum.Incoming (core/kitchen_losses.py).

        Даты — как у фасовки: from включительно, to ЭКСКЛЮЗИВНО.
        """
        return self._transactions_report(date_from, date_to, bar_name,
                                         TOP_PARENT_KITCHEN, 'produktam kuhni',
                                         'Provodki po kuhne', by_day=False, money=True)

    def _transactions_report(self, date_from, date_to, bar_name, top_parent, what, tag,
                             by_day=True, money=False):
        """Общее тело OLAP TRANSACTIONS для розлива, фасовки и кухни.

        by_day: день проводки в группировке. Розливу он нужен (недельные корзины
        XYZ строятся из проводок), фасовке — нет: её баланс и потери считаются
        суммами за период, а XYZ идёт из продаж. Без дня строк столько, сколько
        пар «склад x товар x тип», а не умноженных на число дней с движением
        (с 2026-09-26; суммы те же).

        money: добавить сумму прихода (Sum.Incoming). Сумма расхода
        (Sum.Outgoing) приходит всегда. Кухне нужны обе: её баланс в рублях.
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu provodki po {what}...")
        print(f"   Period: {date_from} - {date_to} (to exclusive)")
        print(f"   Bar: {bar_name if bar_name else 'VSE'}")

        request_body = {
            "reportType": "TRANSACTIONS",
            "buildSummary": "false",
            "groupByRowFields": [
                "Account.Name",
                "Product.Id",
                "Product.Name",
                "Product.MeasureUnit",
            ] + (["DateTime.DateTyped"] if by_day else []) + [
                "TransactionType",
            ],
            "groupByColFields": [],
            "aggregateFields": ["Amount.Out", "Amount.In", "Sum.Outgoing"]
                               + (["Sum.Incoming"] if money else []),
            "filters": {
                "DateTime.DateTyped": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "Product.TopParent": {
                    "filterType": "IncludeValues",
                    "values": [top_parent]
                },
            }
        }

        if bar_name:
            request_body["filters"]["Account.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }

        return self._post_olap_interactive(request_body, tag)

    def get_dish_ingredient_map(self, date_from, date_to, use_cache=True):
        """Связка «блюдо -> ингредиенты» из технологических карт iiko.

        Отвечает на вопрос «какой кег льётся в это блюдо» без сопоставления по
        названиям: и блюдо, и ингредиент приходят как GUID. Нужна, чтобы прицепить
        деньги из отчёта по продажам (DishId) к литрам из проводок (Product.Id).

        Возвращает {dish_guid: [[ingredient_guid, amount], ...]} или None при сбое.
        amount — норма закладки ингредиента на 1 порцию блюда (в основных единицах
        измерения ингредиента), уже разложенная iiko до конечных ингредиентов. Для кега
        в литрах это и есть объём порции, поэтому число используется не только для
        связки «блюдо -> кег», но и как объём при раскладке литров по барменам
        (core/draft_kegs.py).

        ВАЖНО про фильтрацию ингредиентов: в карте лежат не только кеги, но и посуда
        (у литровых позиций «с собой» это «бутылка ПЭТ без пробки 1,0л», 1 шт).
        Что из этого кег — решает вызывающая сторона по множеству Product.Id из
        проводок (там уже отфильтровано по группе «Напитки Розлив» и ЕИ «л»).
        Единицы измерения здесь сознательно не запрашиваются, чтобы не тянуть
        номенклатуру: она отдаётся только по товарам с операциями за 30 дней и на
        старых периодах неполна.

        Из какой карты берётся норма, если их несколько:
        - ревизий на блюдо может быть несколько (getAll отдаёт все карты, чей интервал
          действия пересекает период) — берётся ПОСЛЕДНЯЯ по dateFrom. Складывать
          ревизии нельзя: 0,5 л + 0,5 л дало бы литровую порцию. Раскладка литров при
          этом нормируется на факт списания по проводкам, поэтому смена карты внутри
          периода искажает только пропорцию между блюдами одного кега, а не итог;
        - внутри одной карты строки с одинаковым productId складываются (так iiko
          считает списание);
        - строки с непустым productSizeSpecification («раздельные» карты по размерам,
          в базе таких 48) пропускаются: разрешить размер нечем, DishSize.* в этой базе
          не заполнен. Розлив разведён отдельными блюдами на каждый объём, поэтому на
          его картах таких строк нет; если появятся — блюдо останется без объёма и
          попадёт в диагностику страницы.

        Кэш на диске 24 ч: техкарты меняются редко, а ответ getAll тяжёлый (единицы МБ).
        """
        cache_path = self._assembly_cache_path(date_from, date_to)
        if use_cache:
            cached = self._read_assembly_cache(cache_path)
            if cached is not None:
                return cached

        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return self._fallback_assembly_cache()

        print(f"\n[CHARTS] Zaprashivayu tehkarty {date_from} - {date_to}...")
        started = time.time()
        try:
            response = requests.get(
                f"{self.api.base_url}/v2/assemblyCharts/getAll",
                params={
                    "key": self.token,
                    "dateFrom": date_from,
                    "dateTo": date_to,
                    # Удалённые блюда нужны: позиция могла продаваться в периоде и быть
                    # удалена позже — без неё литры остались бы без денег.
                    "includeDeletedProducts": "true",
                    "includePreparedCharts": "true",
                },
                timeout=(10, 60)
            )
        except Exception as e:
            print(f"[ERROR] Tehkarty: {e}")
            return self._fallback_assembly_cache()

        if response.status_code != 200:
            print(f"[ERROR] Tehkarty: HTTP {response.status_code}: {response.text[:300]}")
            return self._fallback_assembly_cache()

        try:
            payload = response.json()
        except Exception as e:
            print(f"[ERROR] Tehkarty: ne razobran JSON: {e}")
            return self._fallback_assembly_cache()

        # Сначала собираем нормы по каждой карте отдельно, потом оставляем на блюдо
        # только последнюю ревизию — иначе нормы разных ревизий сложатся.
        best = {}   # dish_id -> (dateFrom, {product_id: amount})
        skipped_sizes = 0
        for chart in payload.get('preparedCharts') or []:
            dish_id = chart.get('assembledProductId')
            if not dish_id:
                continue
            amounts = {}
            for item in chart.get('items') or []:
                product_id = item.get('productId')
                if not product_id:
                    continue
                if item.get('productSizeSpecification'):
                    skipped_sizes += 1
                    continue
                try:
                    amount = float(item.get('amount') or 0)
                except (TypeError, ValueError):
                    continue
                amounts[product_id] = amounts.get(product_id, 0.0) + amount
            if not amounts:
                continue
            # dateFrom отсутствует только у аномальных карт — такие проигрывают любой
            # датированной, но лучше пустой строки для сравнения.
            date_from_chart = chart.get('dateFrom') or ''
            current = best.get(dish_id)
            if current is None or date_from_chart >= current[0]:
                best[dish_id] = (date_from_chart, amounts)

        mapping = {dish_id: [[pid, amount] for pid, amount in amounts.items()]
                   for dish_id, (_date, amounts) in best.items()}

        print(f"[OK] Tehkarty: {len(mapping)} blyud, {len(response.content)} bayt, "
              f"{time.time() - started:.1f} s")
        if skipped_sizes:
            print(f"   Propushcheno strok razdelnyh kart po razmeram: {skipped_sizes}")
        self._write_assembly_cache(cache_path, mapping)
        return mapping

    # --- дисковый кэш связки «блюдо -> ингредиенты» ---

    ASSEMBLY_CACHE_TTL = 86400  # 24 часа: техкарты меняются редко

    # Сколько дней держать файлы кэша связки. Файл заводится на КАЖДЫЙ период
    # (ключ — даты запроса), а пресеты страниц сдвигаются ежедневно, поэтому до
    # 2026-09-26 файлы копились в /kultura/cache без конца (несколько новых в
    # день). Две недели с запасом покрывают и TTL, и аварийный фоллбэк: ему нужен
    # только самый свежий файл, а он при чистке не удаляется никогда.
    ASSEMBLY_CACHE_KEEP_DAYS = 14

    # Префикс файлов кэша. v2 — потому что смысл amount изменился: раньше это была
    # сумма норм по всем ревизиям и размерам (годилась только для связки «блюдо -> кег»),
    # теперь норма последней ревизии, на которую умножают порции. Файл v1 дал бы
    # завышенные объёмы, поэтому старые файлы просто перестают читаться.
    ASSEMBLY_CACHE_PREFIX = 'assembly_map_v2_'

    def _assembly_cache_dir(self):
        """Каталог кэша. На проде это том /kultura (переживает редеплой), локально data/."""
        base = '/kultura' if os.path.isdir('/kultura') else \
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data')
        path = os.path.join(base, 'cache')
        try:
            os.makedirs(path, exist_ok=True)
        except Exception as e:
            print(f"[CHARTS CACHE] Ne udalos sozdat {path}: {e}")
        return path

    def _assembly_cache_path(self, date_from, date_to):
        return os.path.join(self._assembly_cache_dir(),
                            f"{self.ASSEMBLY_CACHE_PREFIX}{date_from}_{date_to}.json")

    def _fallback_assembly_cache(self):
        """Аварийный источник связки: любой сохранённый ранее файл, даже протухший.

        Техкарты разливного стабильны (0,5 л остаётся 0,5 л годами), а без связки
        страница теряет деньги в таблице целиком. Поэтому при недоступности iiko
        лучше отдать позавчерашнюю карту, чем ничего. Берём самый свежий файл.
        """
        try:
            directory = self._assembly_cache_dir()
            files = [os.path.join(directory, n) for n in os.listdir(directory)
                     if n.startswith(self.ASSEMBLY_CACHE_PREFIX) and n.endswith('.json')]
        except Exception:
            return None
        if not files:
            return None
        newest = max(files, key=lambda p: os.path.getmtime(p))
        try:
            with open(newest, 'r', encoding='utf-8') as f:
                data = json.load(f)
            age_h = (time.time() - os.path.getmtime(newest)) / 3600
            print(f"[CHARTS CACHE] Avariyno beru {os.path.basename(newest)} "
                  f"({len(data)} blyud, {age_h:.1f} ch)")
            return data
        except Exception as e:
            print(f"[CHARTS CACHE] Avariyny kesh ne prochitan: {e}")
            return None

    def _read_assembly_cache(self, path):
        try:
            age = time.time() - os.path.getmtime(path)
        except OSError:
            return None
        if age > self.ASSEMBLY_CACHE_TTL:
            print(f"[CHARTS CACHE] Kesh protuh ({age / 3600:.1f} ch)")
            return None
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            print(f"[CHARTS CACHE] Iz kesha: {len(data)} blyud ({age / 60:.0f} min)")
            return data
        except Exception as e:
            print(f"[CHARTS CACHE] Ne prochitan {path}: {e}")
            return None

    def _write_assembly_cache(self, path, mapping):
        """Атомарная запись: два gunicorn-воркера могут писать одновременно
        (docs/lessons.md про race-traps)."""
        if not mapping:
            return
        tmp = f"{path}.tmp.{os.getpid()}"
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(mapping, f, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception as e:
            print(f"[CHARTS CACHE] Ne zapisan {path}: {e}")
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return
        self._prune_assembly_cache(keep=path)

    def _prune_assembly_cache(self, keep):
        """Удалить файлы связки старше ASSEMBLY_CACHE_KEEP_DAYS, кроме keep.

        Ошибки чистки не мешают расчёту: худшее последствие — лишний файл на диске.
        """
        cutoff = time.time() - self.ASSEMBLY_CACHE_KEEP_DAYS * 86400
        directory = os.path.dirname(keep)
        try:
            names = os.listdir(directory)
        except OSError:
            return
        for name in names:
            if not (name.startswith(self.ASSEMBLY_CACHE_PREFIX) and name.endswith('.json')):
                continue
            path = os.path.join(directory, name)
            if os.path.abspath(path) == os.path.abspath(keep):
                continue
            try:
                if os.path.getmtime(path) < cutoff:
                    os.unlink(path)
            except OSError:
                pass

    def get_kitchen_sales_report(self, date_from, date_to, bar_name=None):
        """
        Получить OLAP отчет по продажам блюд кухни (исключая напитки)

        date_from: дата начала (строка 'YYYY-MM-DD')
        date_to: дата окончания (строка 'YYYY-MM-DD')
        bar_name: название бара (если None, то все бары)
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu OLAP otchet po kukhne...")
        print(f"   Period: {date_from} - {date_to}")
        if bar_name:
            print(f"   Bar: {bar_name}")
        else:
            print(f"   Bar: VSE")

        # Формируем JSON запрос для OLAP v2 (кухня, без напитков)
        request_body = self._build_kitchen_olap_request(date_from, date_to, bar_name)

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(
                url,
                params=params,
                json=request_body,
                headers=headers,
                timeout=30
            )

            if response.status_code == 200:
                print("[OK] Otchet po kukhne uspeshno poluchen!")
                return response.json()
            else:
                print(f"[ERROR] Oshibka polucheniya otcheta: {response.status_code}")
                print(f"   Otvet servera: {response.text}")
                return None

        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    def get_all_sales_report(self, date_from, date_to, bar_name=None):
        """
        Получить КОМПЛЕКСНЫЙ OLAP отчет по всем продажам (розлив + фасовка + кухня) за ОДИН запрос.
        Оптимизация: 1 HTTP запрос вместо 3 параллельных.

        Args:
            date_from: дата начала (строка 'YYYY-MM-DD')
            date_to: дата окончания (строка 'YYYY-MM-DD')
            bar_name: название бара (если None, то все бары)

        Returns:
            dict с полем 'data' содержащим все записи.
            Каждая запись содержит поле 'DishGroup.TopParent' для разделения категорий:
            - "Напитки Розлив" - разливное пиво
            - "Напитки Фасовка" - фасованное пиво
            - "ЕДА" - кухня
            - прочие (НАБОРЫ, Чай/Кофе, Газ и Пэт, ...) - категория «Прочее»
            Также в каждой записи есть 'Delivery.CustomerCardNumber' - карта лояльности
            на чеке (пусто, если карта не проведена); нужна для чеков с картой/без карты.
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu kompleksny OLAP otchet (razliv + fasovka + kukhnya)...")
        print(f"   Period: {date_from} - {date_to}")
        if bar_name:
            print(f"   Bar: {bar_name}")
        else:
            print(f"   Bar: VSE")

        # Формируем JSON запрос БЕЗ фильтрации по категориям (получим всё сразу)
        request_body = self._build_all_sales_olap_request(date_from, date_to, bar_name)

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        # Retry logic для нестабильного iiko API.
        # ВАЖНО: суммарный бюджет (timeout × попытки + backoff) обязан укладываться
        # в gunicorn --timeout (180с), иначе воркер убьют SIGKILL ещё до ретраев.
        # 2 × 60 + ~2-4с backoff < 180.
        max_retries = 2
        timeout = 60  # per-attempt

        for attempt in range(max_retries):
            try:
                print(f"   [Popitka {attempt + 1}/{max_retries}]...")
                response = requests.post(
                    url,
                    params=params,
                    json=request_body,
                    headers=headers,
                    timeout=timeout
                )

                if response.status_code == 200:
                    data = response.json()
                    total_records = len(data.get('data', []))
                    print(f"[OK] Kompleksny otchet uspeshno poluchen! ({total_records} zapisey)")
                    return data
                else:
                    print(f"[ERROR] Oshibka polucheniya otcheta: {response.status_code}")
                    print(f"   Otvet servera: {response.text}")
                    return None

            except (requests.exceptions.ReadTimeout,
                    requests.exceptions.ConnectTimeout,
                    requests.exceptions.ConnectionError) as e:
                # Ретраим сетевые сбои и таймауты (раньше — только ReadTimeout).
                print(f"[WARN] Setevoy sboy na popitke {attempt + 1}: {e}")
                if attempt < max_retries - 1:
                    time.sleep(2 * (attempt + 1))  # лёгкий backoff
                else:
                    print(f"[ERROR] Sboy posle {max_retries} popytok")
                    return None
            except Exception as e:
                print(f"[ERROR] Oshibka: {e}")
                return None

        return None

    def get_store_operations_report(self, date_from, date_to, bar_name=None):
        """
        Получить отчет по складским операциям с детализацией по товарам

        date_from: дата начала (строка 'DD.MM.YYYY')
        date_to: дата окончания (строка 'DD.MM.YYYY')
        bar_name: название бара (если None, то все бары)

        Возвращает детализированный отчет по всем складским операциям с товарами
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[STORE] Zaprashivayu otchet po skladskim operaciyam...")
        print(f"   Period: {date_from} - {date_to}")
        # Пропускаем вывод bar_name чтобы избежать проблем с кодировкой

        url = f"{self.api.base_url}/reports/storeOperations"
        params = {
            "key": self.token,
            "dateFrom": date_from,
            "dateTo": date_to,
            "productDetalization": "true"
        }

        # Если указан конкретный бар, добавляем его ID
        # TODO: Нужно будет сделать mapping имени бара в его ID
        # if bar_name:
        #     params["stores"] = bar_id

        try:
            response = requests.get(url, params=params, timeout=60)

            if response.status_code == 200:
                print("[OK] Otchet po skladskim operaciyam uspeshno poluchen!")
                # API возвращает XML, парсим его

                # Парсим XML
                root = ET.fromstring(response.text)

                # Извлекаем данные из XML
                items = []
                for item_el in root.findall('storeReportItemDto'):
                    item = {}
                    # Извлекаем все нужные поля
                    for child in item_el:
                        item[child.tag] = child.text

                    items.append(item)

                print(f"[OK] Rasparsen XML: {len(items)} zapisey")
                return items
            else:
                print(f"[ERROR] Oshibka polucheniya otcheta: {response.status_code}")
                print(f"   Otvet servera: {response.text}")
                return None

        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    def get_product_expense_report(self, date_from, date_to, department_id=None):
        """
        Получить отчет по расходу продуктов (товаров) по продажам

        date_from: дата начала (строка 'DD.MM.YYYY')
        date_to: дата окончания (строка 'DD.MM.YYYY')
        department_id: GUID подразделения (если None, нужен ID)
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[PRODUCTS] Zaprashivayu otchet po raskhodu produktov...")
        print(f"   Period: {date_from} - {date_to}")

        # TODO: Нужно получить department_id для каждого бара
        # Пока используем заглушку - этот метод требует GUID подразделения
        if not department_id:
            print("[WARNING] Dlya productExpense nuzhen department GUID")
            return None

        url = f"{self.api.base_url}/reports/productExpense"
        params = {
            "key": self.token,
            "department": department_id,
            "dateFrom": date_from,
            "dateTo": date_to
        }

        try:
            response = requests.get(url, params=params, timeout=60)

            if response.status_code == 200:
                print("[OK] Otchet po raskhodu produktov uspeshno poluchen!")
                return response.json()
            else:
                print(f"[ERROR] Oshibka polucheniya otcheta: {response.status_code}")
                print(f"   Otvet servera: {response.text}")
                return None

        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    def _build_kitchen_olap_request(self, date_from, date_to, bar_name=None):
        """Построить JSON запрос для OLAP отчета по НЕ-напиткам.

        Фильтр — ExcludeValues(Розлив, Фасовка), т.е. в ответе кухня («ЕДА»)
        ПЛЮС «Прочее» (НАБОРЫ, Чай/Кофе, Газ и Пэт). Разделение кухня/прочее
        делается на стороне Python по DishGroup.TopParent == 'ЕДА'.
        """

        request = {
            "reportType": "SALES",
            "groupByRowFields": [
                "Store.Name",
                "DishName",
                "DishGroup.TopParent",
                "DishForeignName",
                "OpenDate.Typed"
            ],
            "groupByColFields": [],
            "aggregateFields": [
                "UniqOrderId",
                "UniqOrderId.OrdersCount",  # Количество уникальных заказов (чеков)
                "DishAmountInt",
                "DishDiscountSumInt",
                "DiscountSum",  # Сумма скидки: все скидки чека (карточка «Скидки»)
                "ProductCostBase.ProductCost",
                "ProductCostBase.OneItem",  # Себестоимость единицы товара
                "ProductCostBase.MarkUp"
            ],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DishGroup.TopParent": {
                    "filterType": "ExcludeValues",
                    "values": ["Напитки Фасовка", "Напитки Розлив"]
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        # Если указан конкретный бар, добавляем фильтр
        if bar_name:
            request["filters"]["Store.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }

        return request

    def _build_all_sales_olap_request(self, date_from, date_to, bar_name=None):
        """
        Построить JSON запрос для комплексного OLAP отчета (все категории за один запрос).
        НЕ фильтрует по DishGroup.TopParent - получаем всё: розлив + фасовку + кухню.

        Поля группировки строк (groupByRowFields) и что от них зависит:
            Store.Name, DishName, DishForeignName, OpenDate.Typed - разрезы отчёта;
            DishGroup.TopParent      - разделение категорий (розлив/фасовка/кухня/прочее);
            UniqOrderId.Id           - подсчёт чеков (total_checks);
            Delivery.CustomerCardNumber - карта лояльности на чеке
                                       (card_checks / nocard_checks на дашборде);
            AuthUser                 - сотрудник, пробивший чек («Авторизовал»):
                                       разбивка карточек дашборда по сотрудникам.
        """

        request = {
            "reportType": "SALES",
            "groupByRowFields": [
                "Store.Name",
                "DishName",
                "DishGroup.TopParent",  # ВАЖНО: нужно для разделения категорий
                "DishForeignName",
                "OpenDate.Typed",
                "UniqOrderId.Id",  # КЛЮЧЕВОЕ: уникальный ID заказа для подсчета чеков
                # Карта лояльности на чеке. Атрибут ЗАКАЗА, а не строки, поэтому строки
                # не размножаются (замер 2026-09-04, все бары: неделя 1779 -> 1779 строк,
                # месяц 7744 -> 7744, выручка и число чеков без изменений; JSON +8%).
                # Питает метрики card_checks / nocard_checks дашборда. Если поле убрать,
                # эти метрики молча обнулятся - см. tests/test_dashboard_loyalty_checks.py.
                "Delivery.CustomerCardNumber",
                # Сотрудник, пробивший чек. Единый ключ личности сотрудника (аудит #11).
                # У чека один AuthUser, поэтому строки не размножаются (замер 2026-09-04,
                # все бары: неделя 1779 -> 1779 строк, месяц 7744 -> 7744, выручка и чеки
                # без изменений, JSON +8-9%, время то же; чеков с двумя AuthUser - 0).
                # Питает разбивку карточек по сотрудникам (/api/employee-metrics-breakdown):
                # без поля она молча опустеет - см. tests/test_dashboard_employee_breakdown.py.
                "AuthUser"
            ],
            "groupByColFields": [],
            "aggregateFields": [
                "UniqOrderId.OrdersCount",  # Количество уникальных заказов (чеков)
                "DishAmountInt",
                "DishDiscountSumInt",
                "DiscountSum",  # Сумма скидки: все скидки чека (карточка «Скидки»)
                "ProductCostBase.ProductCost",
                "ProductCostBase.OneItem",  # Себестоимость единицы товара
                "ProductCostBase.MarkUp"
            ],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                # НЕ фильтруем по DishGroup.TopParent - получаем ВСЁ
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        # Если указан конкретный бар, добавляем фильтр
        if bar_name:
            request["filters"]["Store.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }

        return request

    def get_discount_types_report(self, date_from, date_to, bar_name=None):
        """Сумма скидок по видам за период — вкладка «Виды скидок» карточки «Скидки».

        Группировка ItemSaleEventDiscountType («Наименование скидки, надбавки» строки
        чека): у строки ровно одно название, поэтому деньги по видам не двоятся, а их
        сумма равна Σ DiscountSum карточки. Поле чека OrderDiscount.Type не годится:
        при двух скидках на чеке iiko склеивает названия через запятую (урок «Скидка
        чека в iiko — список через запятую», docs/lessons.md).

        Второе поле группировки — NonCashPaymentType («Безналичный тип оплаты»): им
        подписывается скидка без названия. Так iiko записывает чек, закрытый без
        оплаты безналичным типом-списанием: вся цена позиций уходит в DiscountSum, а
        названия скидки нет (2026: два чека типа «Пролив» на Большом пр., 30 710 ₽ —
        все безымянные скидки года). У обычной оплаты поле пустое, деньги и чеки
        названных видов от второго поля не меняются (сверено на 2026 году).

        Фильтры — те же, что у единого запроса дашборда (_build_all_sales_olap_request):
        период, бар, без удалённых строк и чеков. Иначе итог вкладки разошёлся бы с
        карточкой. Плюс один свой: только строки со скидкой (DiscountPercent > 0) —
        см. комментарий у фильтра.

        Агрегаты: DiscountSum — сумма скидки вида; UniqOrderId.OrdersCount — чеки,
        где этот вид лёг хотя бы на одну позицию (по видам не складываются: чек с
        двумя скидками есть у обеих).

        Args:
            date_from, date_to: 'YYYY-MM-DD'; date_to — исключительная граница iiko
                (вызывающий сдвигает её на +1 день, как для единого запроса)
            bar_name: склад iiko (Store.Name) или None — вся сеть

        Returns:
            {'data': [строки iiko]} — пустой период даёт {'data': []};
            None — сбой iiko (вызывающий отвечает ошибкой, а не нулями).
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu skidki po vidam: {date_from} - {date_to}, bar: {bar_name or 'VSE'}")
        filters = dict(self._build_all_sales_olap_request(date_from, date_to, bar_name)["filters"])
        # Только строки, где скидка есть. Без фильтра группа «без названия» собирает и
        # все позиции без скидки, и её «чеки» — почти все чеки периода (ноябрь 2026:
        # 2 102 при одном чеке с безымянной скидкой). На суммы фильтр не влияет: у строки
        # со скидкой процент больше нуля, отрицательных скидок нет (надбавки — в
        # IncreaseSum); на 2026 году у строк с процентом <= 0 DiscountSum ровно 0.
        # Фильтр — по проценту: DiscountSum в iiko не фильтруется (filteringAllowed
        # false), DiscountPercent — да. Процент — доля (1 = 100%), верх 1000 — с запасом.
        filters["DiscountPercent"] = {"filterType": "Range", "from": 0, "to": 1000,
                                      "includeLow": False, "includeHigh": True}
        request_body = {
            "reportType": "SALES",
            "buildSummary": "false",
            "groupByRowFields": ["ItemSaleEventDiscountType", "NonCashPaymentType"],
            "groupByColFields": [],
            "aggregateFields": ["DiscountSum", "UniqOrderId.OrdersCount"],
            "filters": filters,
        }

        url = f"{self.api.base_url}/v2/reports/olap"
        try:
            response = requests.post(url, params={"key": self.token}, json=request_body,
                                     headers={"Content-Type": "application/json"}, timeout=60)
            if response.status_code != 200:
                print(f"[ERROR] OLAP skidki po vidam: HTTP {response.status_code}: {response.text[:300]}")
                return None
            rows = response.json().get('data', []) or []
        except Exception as e:
            print(f"[ERROR] OLAP skidki po vidam: {e}")
            return None

        print(f"[OK] OLAP skidki po vidam: {len(rows)} strok")
        return {'data': rows}

    def _build_olap_request(self, date_from, date_to, bar_name=None, draft=False,
                            include_waiter=False, include_dish_id=False, lean=False):
        """Построить JSON запрос для OLAP отчета v2

        draft: True - разливное пиво, False - фасованное пиво
        include_waiter: True - добавить поля с информацией об официантах
        include_dish_id: True - добавить DishId (нужен только /packaging, чтобы
            связывать продажи с проводками склада по GUID). Остальные вызывающие
            (revenue_metrics, knowledge_graph, отчёт с официантами) форму строки
            не меняют.
        lean: True - только три агрегата, которые читает страница /packaging
            (количество, выручка со скидкой, себестоимость). Остальные вызывающие
            получают полный набор, как раньше.
        """

        # Определяем группу напитков
        drink_group = TOP_PARENT_DRAFT if draft else TOP_PARENT_BOTTLES

        # Базовая структура запроса согласно документации
        groupByRowFields = [
            "Store.Name",
            "DishName",
            "DishGroup.ThirdParent",
            "DishForeignName",
            "OpenDate.Typed"
        ]
        if include_dish_id:
            groupByRowFields.append("DishId")

        # Добавляем поля официантов если требуется
        if include_waiter:
            # Идентичность сотрудника во всех отчётах — AuthUser ("Авторизовал", кто пробил
            # чек): единый ключ для согласованных метрик (аудит OLAP #11). AuthUser — одно
            # поле, дублирования строк (как было бы с OrderWaiter.Name) не создаёт. Геттеры
            # переименовывают AuthUser -> WaiterName в ответе (_alias_auth_to_waiter),
            # поэтому downstream продолжает читать ключ WaiterName.
            groupByRowFields.append("AuthUser")

        request = {
            "reportType": "SALES",
            "groupByRowFields": groupByRowFields,
            "groupByColFields": [],
            "aggregateFields": [
                "DishAmountInt",
                "DishDiscountSumInt",
                "ProductCostBase.ProductCost",
            ] if lean else [
                "UniqOrderId",
                "UniqOrderId.OrdersCount",  # Количество уникальных заказов (чеков)
                "DishAmountInt",
                "DishDiscountSumInt",
                "DiscountSum",  # Сумма скидки: все скидки чека (карточка «Скидки»)
                "ProductCostBase.ProductCost",
                "ProductCostBase.OneItem",  # Себестоимость единицы товара
                "ProductCostBase.MarkUp"
            ],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DishGroup.TopParent": {
                    "filterType": "IncludeValues",
                    "values": [drink_group]
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        # Если указан конкретный бар, добавляем фильтр
        if bar_name:
            request["filters"]["Store.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }

        return request

    def _build_orders_count_request(self, bar_name, date_from, date_to):
        """
        Создать OLAP запрос для подсчета КОЛИЧЕСТВА ЧЕКОВ (заказов)

        ВАЖНО: Этот запрос НЕ группирует по DishName, только по Store.Name и дате.
        Это даёт правильное количество уникальных заказов без дублирования.

        Args:
            bar_name: str - название бара или None для всех баров
            date_from: str - начальная дата в формате YYYY-MM-DD
            date_to: str - конечная дата в формате YYYY-MM-DD

        Returns:
            dict - OLAP запрос для подсчета заказов
        """
        # Группируем ТОЛЬКО по бару и дате, БЕЗ DishName!
        groupByRowFields = [
            "Store.Name",
            "OpenDate.Typed"
        ]

        request = {
            "reportType": "SALES",
            "groupByRowFields": groupByRowFields,
            "groupByColFields": [],
            "aggregateFields": [
                "UniqOrderId.OrdersCount"  # Количество уникальных заказов
            ],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        # Если указан конкретный бар, добавляем фильтр
        if bar_name:
            request["filters"]["Store.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }

        return request

    def get_orders_count(self, bar_name, date_from, date_to):
        """
        Получить количество заказов (чеков) за период

        Args:
            bar_name: str - название бара или None для всех баров
            date_from: str - начальная дата в формате YYYY-MM-DD
            date_to: str - конечная дата в формате YYYY-MM-DD

        Returns:
            int - количество уникальных заказов
        """
        request = self._build_orders_count_request(bar_name, date_from, date_to)

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(url, params=params, json=request, headers=headers, timeout=60)

            if response.status_code == 200:
                result = response.json()
                # Суммируем количество заказов из всех записей
                total_orders = 0
                for record in result.get('data', []):
                    orders = record.get('UniqOrderId.OrdersCount', 0)
                    total_orders += int(orders) if orders else 0

                return total_orders
            else:
                print(f"[ERROR] OLAP orders count request failed: {response.status_code}")
                print(f"[ERROR] Response: {response.text}")
                return 0

        except Exception as e:
            print(f"[ERROR] Failed to get orders count: {e}")
            return 0

    # ============ Методы для дашборда сотрудника ============

    def get_bottles_sales_by_waiter_report(self, date_from, date_to, bar_name=None):
        """
        Получить OLAP отчет по продажам фасованного пива с информацией об официантах

        date_from: дата начала (строка 'YYYY-MM-DD')
        date_to: дата окончания (строка 'YYYY-MM-DD')
        bar_name: название бара (если None, то все бары)
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu OLAP otchet po fasovke s oficiantami...")
        print(f"   Period: {date_from} - {date_to}")
        if bar_name:
            print(f"   Bar: {bar_name}")
        else:
            print(f"   Bar: VSE")

        # Формируем JSON запрос для OLAP v2 (фасовка + официанты)
        request_body = self._build_olap_request(date_from, date_to, bar_name, draft=False, include_waiter=True)

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(
                url,
                params=params,
                json=request_body,
                headers=headers,
                timeout=30
            )

            if response.status_code == 200:
                print("[OK] Otchet po fasovke s oficiantami uspeshno poluchen!")
                return self._alias_auth_to_waiter(_checked_olap(
                    response.json(), 'DishDiscountSumInt', 'DishAmountInt', 'ProductCostBase.ProductCost'))
            else:
                print(f"[ERROR] Oshibka polucheniya otcheta: {response.status_code}")
                print(f"   Otvet servera: {response.text}")
                return None

        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    def get_kitchen_sales_by_waiter_report(self, date_from, date_to, bar_name=None):
        """
        Получить OLAP отчет по продажам кухни с информацией об официантах

        date_from: дата начала (строка 'YYYY-MM-DD')
        date_to: дата окончания (строка 'YYYY-MM-DD')
        bar_name: название бара (если None, то все бары)
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu OLAP otchet po kukhne s oficiantami...")
        print(f"   Period: {date_from} - {date_to}")
        if bar_name:
            print(f"   Bar: {bar_name}")
        else:
            print(f"   Bar: VSE")

        # Формируем JSON запрос для OLAP v2 (кухня + официанты)
        request_body = self._build_kitchen_olap_request_with_waiter(date_from, date_to, bar_name)

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(
                url,
                params=params,
                json=request_body,
                headers=headers,
                timeout=30
            )

            if response.status_code == 200:
                print("[OK] Otchet po kukhne s oficiantami uspeshno poluchen!")
                return self._alias_auth_to_waiter(_checked_olap(
                    response.json(), 'DishDiscountSumInt', 'DishAmountInt', 'ProductCostBase.ProductCost'))
            else:
                print(f"[ERROR] Oshibka polucheniya otcheta: {response.status_code}")
                print(f"   Otvet servera: {response.text}")
                return None

        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    def get_cancelled_orders_by_waiter(self, date_from, date_to, bar_name=None):
        """
        Получить OLAP отчет по отмененным/возвращенным позициям с информацией об официантах

        date_from: дата начала (строка 'YYYY-MM-DD')
        date_to: дата окончания (строка 'YYYY-MM-DD')
        bar_name: название бара (если None, то все бары)
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu OLAP otchet po otmenam/vozvratam...")
        print(f"   Period: {date_from} - {date_to}")
        if bar_name:
            print(f"   Bar: {bar_name}")
        else:
            print(f"   Bar: VSE")

        # Формируем JSON запрос для OLAP v2 (отмены + официанты)
        request_body = self._build_cancelled_orders_request(date_from, date_to, bar_name)

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(
                url,
                params=params,
                json=request_body,
                headers=headers,
                timeout=30
            )

            if response.status_code == 200:
                print("[OK] Otchet po otmenam/vozvratam uspeshno poluchen!")
                return self._alias_auth_to_waiter(_checked_olap(response.json(), 'OrderNum'))
            else:
                print(f"[ERROR] Oshibka polucheniya otcheta: {response.status_code}")
                return None

        except Exception as e:
            print(f"[ERROR] OLAP cancelled {type(e).__name__}")
            return None

    def _build_kitchen_olap_request_with_waiter(self, date_from, date_to, bar_name=None):
        """Построить JSON запрос для OLAP отчета по НЕ-напиткам с официантами.

        Как _build_kitchen_olap_request: в ответе кухня («ЕДА») ПЛЮС «Прочее»;
        разделение делается получателем по DishGroup.TopParent == 'ЕДА'.
        """

        request = {
            "reportType": "SALES",
            "groupByRowFields": [
                "Store.Name",
                "DishName",
                "DishGroup.TopParent",
                "DishForeignName",
                "OpenDate.Typed",
                "AuthUser"  # Сотрудник (Авторизовал) — единый ключ идентичности (аудит OLAP #11)
            ],
            "groupByColFields": [],
            "aggregateFields": [
                "UniqOrderId",
                "UniqOrderId.OrdersCount",
                "DishAmountInt",
                "DishDiscountSumInt",
                "DiscountSum",
                "ProductCostBase.ProductCost",
                "ProductCostBase.OneItem",
                "ProductCostBase.MarkUp"
            ],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DishGroup.TopParent": {
                    "filterType": "ExcludeValues",
                    "values": ["Напитки Фасовка", "Напитки Розлив"]
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        if bar_name:
            request["filters"]["Store.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }

        return request

    def _build_cancelled_orders_request(self, date_from, date_to, bar_name=None):
        """Построить JSON запрос для OLAP отчета по отмененным/возвращенным позициям"""

        request = {
            "reportType": "SALES",
            "groupByRowFields": [
                "AuthUser"
            ],
            "groupByColFields": [],
            "aggregateFields": [
                "OrderNum"  # Количество удалённых чеков
            ],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                # Только удаленные/возвращенные позиции (исключаем NOT_DELETED)
                "DeletedWithWriteoff": {
                    "filterType": "ExcludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        if bar_name:
            request["filters"]["Store.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }

        return request

    def get_employee_aggregated_metrics(self, date_from, date_to, bar_name=None):
        """
        Получить агрегированные метрики по каждому сотруднику.
        Группировка только по AuthUser ("Авторизовал") - API сам агрегирует данные.

        Возвращает dict с ключами по именам сотрудников:
        {
            "Иван Петров": {
                "UniqOrderId": 435,  # количество уникальных чеков
                "DishDiscountSumInt": 752912.00,  # выручка
                "DiscountSum": 23622.00,  # сумма скидок
                ...
            }
        }
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu agregirovannye metriki po sotrudnikam...")
        print(f"   Period: {date_from} - {date_to}")
        if bar_name:
            print(f"   Bar: {bar_name}")
        else:
            print(f"   Bar: VSE")

        request = {
            "reportType": "SALES",
            "groupByRowFields": [
                "AuthUser"  # "Авторизовал" — кто пробил чек
            ],
            "groupByColFields": [],
            "aggregateFields": [
                "UniqOrderId",              # ID заказа (нужен для OrdersCount)
                "UniqOrderId.OrdersCount",  # Количество уникальных чеков
                "DishDiscountSumInt",        # Выручка
                "DiscountSum",              # Сумма скидок
                "DishAmountInt"             # Количество блюд
            ],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        if bar_name:
            request["filters"]["Store.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(
                url,
                params=params,
                json=request,
                headers=headers,
                timeout=90
            )

            if response.status_code == 200:
                result = _checked_olap(response.json(), 'UniqOrderId.OrdersCount', 'DishDiscountSumInt',
                                       'DiscountSum', 'DishAmountInt')
                print("[OK] Agregirovannye metriki polucheny!")

                # Преобразуем в dict по именам сотрудников (AuthUser = "Авторизовал")
                employees_data = {}
                for record in result.get('data', []):
                    auth_user = record.get('AuthUser', '')
                    if auth_user:
                        employees_data[auth_user] = record

                return employees_data
            else:
                print(f"[ERROR] Oshibka: {response.status_code}")
                print(f"   Otvet: {response.text}")
                return None

        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    def get_employee_discount_checks(self, date_from, date_to, bar_name=None, employee=None):
        """
        Детализация скидок ДО ЧЕКА по сотруднику: каждый чек со скидкой —
        с типом скидки и суммой. Отвечает на вопрос «кто кому сколько списывает».

        Группировка: AuthUser ("Авторизовал", кто пробил) + OpenDate.Typed + Store.Name +
        OrderNum + OrderDiscount.Type + Delivery.CustomerName + Delivery.Phone.
        Ключ чека = дата + касса + номер, потому что OrderNum уникален только в пределах
        одного учётного дня и кассы (см. lessons.md).

        Гость: Delivery.CustomerName / Delivery.CustomerCardNumber заполнены ТОЛЬКО если на чеке
        проведена карта лояльности (опознан гость). Пустое имя/карта = карта не проводилась —
        это и есть пометка чеков с лояльностью (тот же механизм, что на странице /discounts).
        Delivery.Phone в OLAP для зала всегда пуст; телефон, если гость регистрировался по нему,
        попадает в Delivery.CustomerCardNumber (проверено на живых данных 2026-06-17).

        Меры: DiscountSum (сумма скидки), DishDiscountSumInt (сумма со скидкой — что заплатил гость),
        DishSumInt (полная сумма чека без скидки — база для процента скидки: DiscountSum/DishSumInt).

        Фильтры: только действующие чеки (DeletedWithWriteoff/OrderDeleted = NOT_DELETED) —
        скидка это отдельный механизм от «удаления со списанием за счёт заведения».
        Отбор чеков именно со скидкой (DiscountSum > 0) делается ПОСТОБРАБОТКОЙ:
        живой сервер запрещает фильтрацию по DiscountSum
        (HTTP 400 "Filtering is not allowed for field 'DiscountSum'", проверено 2026-06-13).
        Поэтому всегда передавайте employee, чтобы выборка была ограничена одним сотрудником.

        Параметры:
            bar_name — Store.Name бара (None = все бары)
            employee — значение AuthUser для фильтра по одному сотруднику (None = все)

        Возвращает сырой OLAP-ответ {data, summary} с алиасом AuthUser -> WaiterName.
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Detalizatsiya skidok po chekam...")
        print(f"   Period: {date_from} - {date_to}")
        print(f"   Bar: {bar_name or 'VSE'}, Employee: {employee or 'VSE'}")

        request = {
            "reportType": "SALES",
            "groupByRowFields": [
                "AuthUser",                  # "Авторизовал" — кто пробил чек (единый ключ идентичности)
                "OpenDate.Typed",            # учётный день (часть ключа чека)
                "Store.Name",                # касса/бар (часть ключа чека)
                "OrderNum",                  # номер чека (уникален только в пределах дня+кассы)
                "OrderDiscount.Type",          # тип скидки — "кому/за что" списано
                "Delivery.CustomerName",       # ФИО гостя (заполнено, если проведена карта лояльности)
                "Delivery.CustomerCardNumber"  # карта/телефон гостя — идентификатор лояльности
                                               # (для гостей, зарегистрированных по телефону, тут телефон;
                                               #  Delivery.Phone в OLAP для зала всегда пуст — проверено 2026-06-17)
            ],
            "groupByColFields": [],
            "aggregateFields": [
                "DiscountSum",          # сумма скидки
                "DishDiscountSumInt",   # сумма чека со скидкой (что гость заплатил)
                "DishSumInt"            # полная сумма чека без скидки (база для % скидки)
            ],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        if bar_name:
            request["filters"]["Store.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }

        if employee:
            request["filters"]["AuthUser"] = {
                "filterType": "IncludeValues",
                "values": [employee]
            }

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(
                url, params=params, json=request, headers=headers, timeout=90
            )
            if response.status_code == 200:
                print("[OK] Detalizatsiya skidok poluchena!")
                return self._alias_auth_to_waiter(response.json())
            print(f"[ERROR] Oshibka: {response.status_code}")
            print(f"   Otvet: {response.text}")
            return None
        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    def get_kpi_olap_data(self, date_from, date_to):
        """
        Получить все OLAP данные для расчёта KPI за 2 легковесных запроса (вместо 4 тяжёлых).

        Запрос 1 (summary): группировка только по AuthUser
            -> чеки, выручка, скидки (~30-50 строк)
        Запрос 2 (categories): группировка по AuthUser + DishGroup.TopParent
            -> доли категорий, наценка (~100-200 строк) и чеки с категорией:
               UniqOrderId.OrdersCount в строке группы = уникальные чеки
               сотрудника, где есть хотя бы одна позиция этой группы (строка
               «ЕДА» -> KPI «Доля чеков с едой»). Складывать чеки между
               группами нельзя: чек с пивом и едой есть в обеих строках.

        Текущие 4 запроса возвращают тысячи строк (группировка по DishName × Store × Date),
        что создаёт нагрузку на сервер и сеть. Эти 2 запроса возвращают только агрегаты.

        Returns:
            dict {'summary': {name: {...}}, 'categories': {name: [...]}} или None при ошибке
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        base_filters = {
            "OpenDate.Typed": {
                "filterType": "DateRange",
                "periodType": "CUSTOM",
                "from": date_from,
                "to": date_to
            },
            "DeletedWithWriteoff": {
                "filterType": "IncludeValues",
                "values": ["NOT_DELETED"]
            },
            "OrderDeleted": {
                "filterType": "IncludeValues",
                "values": ["NOT_DELETED"]
            }
        }

        # Запрос 1: сводка по сотрудникам (чеки, выручка, скидки)
        summary_request = {
            "reportType": "SALES",
            "buildSummary": "false",
            "groupByRowFields": ["AuthUser"],
            "groupByColFields": [],
            "aggregateFields": [
                "UniqOrderId.OrdersCount",
                "DishDiscountSumInt",
                "DiscountSum"
            ],
            "filters": base_filters
        }

        # Запрос 2: разбивка по категориям (доли, наценка, чеки с категорией).
        # Чеки группы считает iiko (уникальные заказы внутри строки): сверено
        # 2026-10-06 за сентябрь 2026 — UniqOrderId.OrdersCount = UniqOrderId
        # («Чеков») во всех 54 строках, сумма по людям = итог баров.
        categories_request = {
            "reportType": "SALES",
            "buildSummary": "false",
            "groupByRowFields": ["AuthUser", "DishGroup.TopParent"],
            "groupByColFields": [],
            "aggregateFields": [
                "DishDiscountSumInt",
                "ProductCostBase.ProductCost",
                "ProductCostBase.MarkUp",
                "UniqOrderId.OrdersCount"
            ],
            "filters": base_filters
        }

        print(f"\n[OLAP KPI] 2 zaprosa: summary + categories, period {date_from} - {date_to}")

        def fetch_olap(request_body, label):
            try:
                response = requests.post(
                    url, params=params, json=request_body,
                    headers=headers, timeout=60
                )
                if response.status_code == 200:
                    data = _checked_olap(response.json(), *request_body['groupByRowFields'],
                                         *request_body['aggregateFields'])
                    print(f"[OK] OLAP KPI {label}: {len(data.get('data', []))} rows")
                    return data
                else:
                    print(f"[ERROR] OLAP KPI {label}: HTTP {response.status_code}")
                    return None
            except Exception as e:
                print(f"[ERROR] OLAP KPI {label}: {type(e).__name__}")
                return None

        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as executor:
            future_summary = executor.submit(fetch_olap, summary_request, "summary")
            future_categories = executor.submit(fetch_olap, categories_request, "categories")

            summary_raw = future_summary.result()
            categories_raw = future_categories.result()

        # Сбой любого из двух запросов — ошибка всего расчёта, а не нули: без
        # categories доли кухни/розлива и «Доля чеков с едой» молча стали бы 0
        # и KPI заплатил бы ×0 (правило «частичный сбой — ошибка, а не нули»,
        # docs/olap-agent.md). Роут отвечает 503.
        if summary_raw is None or categories_raw is None:
            return None

        # Парсинг summary: {waiter_name: {total_checks, total_revenue, discount_sum}}
        summary = {}
        for row in summary_raw.get('data', []):
            name = row.get('AuthUser', '')
            if name:
                summary[name] = {
                    'total_checks': int(row.get('UniqOrderId.OrdersCount', 0) or 0),
                    'total_revenue': float(row.get('DishDiscountSumInt', 0) or 0),
                    'discount_sum': float(row.get('DiscountSum', 0) or 0),
                }

        # Парсинг categories: {waiter_name: [{category, revenue, cost, markup, checks}]}
        categories = {}
        if categories_raw:
            for row in categories_raw.get('data', []):
                name = row.get('AuthUser', '')
                category = row.get('DishGroup.TopParent', '')
                if name:
                    if name not in categories:
                        categories[name] = []
                    categories[name].append({
                        'category': category,
                        'revenue': float(row.get('DishDiscountSumInt', 0) or 0),
                        'cost': float(row.get('ProductCostBase.ProductCost', 0) or 0),
                        'markup': float(row.get('ProductCostBase.MarkUp', 0) or 0),
                        'checks': int(row.get('UniqOrderId.OrdersCount', 0) or 0),
                    })

        # Два отчёта используют один фильтр продаж. В одной группировке
        # сотрудник не может исчезнуть при наличии продаж в другой.
        if summary.keys() != categories.keys():
            return None
        print(f"[OK] OLAP KPI parsed: {len(summary)} employees in summary, "
              f"{len(categories)} in categories")

        return {'summary': summary, 'categories': categories}

    def get_dish_sales_by_waiter(self, date_from, date_to, dish_names, bar_name=None):
        """Продажи КОНКРЕТНЫХ блюд по сотрудникам — источник custom-KPI на блюдо.

        Нужен KPI вида «продажи брискетов и щёчек»: каталог метрик считает
        агрегаты (доли, чеки, выручка), а тут — штуки и деньги по названным
        позициям меню. Фильтр по DishName держит ответ маленьким (несколько
        блюд x сотрудники), поэтому запрос можно звать на каждый расчёт ЗП.

        Args:
            dish_names: список названий блюд ровно как в iiko (их отдаёт
                        get_dish_names, из него же выбирает менеджер)

        Returns:
            {waiter_name: {dish_name: {'count': float, 'revenue': float}}} —
            имена блюд как в ответе OLAP; сопоставление с настройкой делает
            вызывающая сторона (routes/employee.py) через normalize_dish_name.
            Пустой dict — нет продаж или блюда не заданы. None — сбой.
        """
        names = [n for n in (dish_names or []) if isinstance(n, str) and n.strip()]
        if not names:
            return {}
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu prodazhi blyud po sotrudnikam: {len(names)} poziciy")

        request = {
            "reportType": "SALES",
            "buildSummary": "false",
            "groupByRowFields": ["AuthUser", "DishName"],
            "groupByColFields": [],
            "aggregateFields": ["DishAmountInt", "DishDiscountSumInt"],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DishName": {
                    "filterType": "IncludeValues",
                    "values": names
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }
        if bar_name:
            request["filters"]["Store.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }

        url = f"{self.api.base_url}/v2/reports/olap"
        try:
            response = requests.post(url, params={"key": self.token}, json=request,
                                     headers={"Content-Type": "application/json"},
                                     timeout=60)
            if response.status_code != 200:
                print(f"[ERROR] OLAP prodazhi blyud: HTTP {response.status_code}")
                return None
            rows = _checked_olap(response.json(), 'DishName', 'DishAmountInt', 'DishDiscountSumInt')['data']
        except Exception as e:
            print(f"[ERROR] OLAP prodazhi blyud: {type(e).__name__}")
            return None

        by_waiter = {}
        for row in rows:
            waiter = row.get('AuthUser', '')
            dish = row.get('DishName', '')
            if not waiter or not dish:
                continue
            try:
                count = float(row.get('DishAmountInt', 0) or 0)
                revenue = float(row.get('DishDiscountSumInt', 0) or 0)
            except (TypeError, ValueError):
                return None
            cell = by_waiter.setdefault(waiter, {}).setdefault(dish, {'count': 0.0, 'revenue': 0.0})
            cell['count'] += count
            cell['revenue'] += revenue

        print(f"[OK] OLAP prodazhi blyud: {len(rows)} strok, sotrudnikov {len(by_waiter)}")
        return by_waiter

    def get_discount_checks_by_waiter(self, date_from, date_to, bar_name=None):
        """Чеки со скидкой по сотрудникам и названию скидки — источник KPI «сколько
        раз провели скидку» (с октября 2026: «ЯндексКарты Лагер» за отзыв на
        Яндекс Картах).

        Группировка AuthUser + ItemSaleEventDiscountType, агрегат
        UniqOrderId.OrdersCount: в строке «сотрудник × скидка» — уникальные чеки
        сотрудника, где эта скидка легла хотя бы на одну позицию. Скидка на чек,
        которую iiko разложил на несколько позиций, — всё равно один чек.

        Почему не OrderDiscount.Type: это поле уровня чека, и при двух скидках
        на чеке iiko отдаёт их одной строкой через запятую («Orderia, Брецель к
        пиву», проверено 2026-10-09). Точное совпадение по названию потеряло бы
        чеки, где гость ещё и провёл карту лояльности. ItemSaleEventDiscountType —
        поле позиции, у строки ровно одно название (урок «Скидка чека в iiko —
        список через запятую», docs/lessons.md).

        Фильтра по названию в запросе нет: сопоставление делает вызывающая
        сторона (core/kpi_calculator.normalize_discount_name — без регистра и
        пробелов), чтобы небольшая разница в написании не превратилась молча в
        ноль. Ответ маленький: сотрудники × названия скидок за период.

        Returns:
            {waiter_name: {discount_name: checks}} — позиции без скидки (пустое
            название) пропущены. None — запрос не удался: вызывающая сторона
            отвечает ошибкой, а не нулями (премия по KPI зависит от этого числа).
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu cheki so skidkami po sotrudnikam: {date_from} - {date_to}")

        request = {
            "reportType": "SALES",
            "buildSummary": "false",
            "groupByRowFields": ["AuthUser", "ItemSaleEventDiscountType"],
            "groupByColFields": [],
            "aggregateFields": ["UniqOrderId.OrdersCount"],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }
        if bar_name:
            request["filters"]["Store.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }

        url = f"{self.api.base_url}/v2/reports/olap"
        try:
            response = requests.post(url, params={"key": self.token}, json=request,
                                     headers={"Content-Type": "application/json"},
                                     timeout=60)
            if response.status_code != 200:
                print(f"[ERROR] OLAP cheki so skidkami: HTTP {response.status_code}")
                return None
            rows = _checked_olap(response.json(), 'ItemSaleEventDiscountType', 'UniqOrderId.OrdersCount')['data']
        except Exception as e:
            print(f"[ERROR] OLAP cheki so skidkami: {type(e).__name__}")
            return None

        by_waiter = {}
        for row in rows:
            waiter = row.get('AuthUser', '')
            discount = row.get('ItemSaleEventDiscountType') or ''
            if not waiter or not str(discount).strip():
                continue
            try:
                checks = int(float(row.get('UniqOrderId.OrdersCount', 0) or 0))
            except (TypeError, ValueError):
                return None
            cell = by_waiter.setdefault(waiter, {})
            cell[discount] = cell.get(discount, 0) + checks

        print(f"[OK] OLAP cheki so skidkami: {len(rows)} strok, sotrudnikov {len(by_waiter)}")
        return by_waiter

    # ---------- Карточка «KPI» дашборда (2026-12-14): счётчики бара по дням ----------
    #
    # KPI бара считается по дням с закрытой кассовой сменой бара (core/dashboard_kpi.py),
    # поэтому три счётчика ниже группируются по складу и учётному дню: вызывающая
    # сторона оставляет только нужные дни и бары. Один запрос на месяц периода
    # обслуживает и один бар (фильтр Store.Name), и всю сеть (без фильтра, строки
    # делятся по складу). Сбой - None: KPI по нулям был бы неверным, а не пустым.

    def _store_day_rows(self, label, group_fields, aggregate_fields, filters, bar_name=None):
        """Запрос SALES со строками «склад × учётный день × ...»: список строк или None."""
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None
        filters = dict(filters)
        if bar_name:
            filters["Store.Name"] = {"filterType": "IncludeValues", "values": [bar_name]}
        request = {
            "reportType": "SALES",
            "buildSummary": "false",
            "groupByRowFields": ["Store.Name", "OpenDate.Typed"] + list(group_fields),
            "groupByColFields": [],
            "aggregateFields": list(aggregate_fields),
            "filters": filters,
        }
        url = f"{self.api.base_url}/v2/reports/olap"
        try:
            response = requests.post(url, params={"key": self.token}, json=request,
                                     headers={"Content-Type": "application/json"},
                                     timeout=60)
            if response.status_code != 200:
                print(f"[ERROR] OLAP {label}: HTTP {response.status_code}: {response.text[:300]}")
                return None
            rows = response.json().get('data', []) or []
        except Exception as e:
            print(f"[ERROR] OLAP {label}: {e}")
            return None
        print(f"[OK] OLAP {label}: {len(rows)} strok")
        return rows

    @staticmethod
    def _sales_period_filters(date_from, date_to):
        """Период по учётному дню и только неудалённые позиции и заказы (как у продаж дашборда)."""
        return {
            "OpenDate.Typed": {
                "filterType": "DateRange",
                "periodType": "CUSTOM",
                "from": f"{date_from}",
                "to": f"{date_to}"
            },
            "DeletedWithWriteoff": {"filterType": "IncludeValues", "values": ["NOT_DELETED"]},
            "OrderDeleted": {"filterType": "IncludeValues", "values": ["NOT_DELETED"]},
        }

    def get_discount_checks_by_store_day(self, date_from, date_to, bar_name=None):
        """Чеки со скидкой по складу, дню и названию скидки - KPI «сколько раз провели
        скидку» для бара (с октября 2026 - «ЯндексКарты Лагер»).

        Как get_discount_checks_by_waiter, но без сотрудника: UniqOrderId.OrdersCount
        в строке «склад × день × скидка» - уникальные чеки, где скидка легла хотя бы
        на одну позицию. Чек принадлежит одному складу и дню, поэтому сумма по дням
        точная; у сотрудников чек, позиции которого пробили двое, был бы у обоих.

        Returns:
            [{'store', 'day', 'discount', 'checks'}] - позиции без скидки пропущены;
            None - запрос не удался.
        """
        rows = self._store_day_rows(
            'cheki so skidkami po skladam', ["ItemSaleEventDiscountType"],
            ["UniqOrderId.OrdersCount"], self._sales_period_filters(date_from, date_to), bar_name)
        if rows is None:
            return None
        out = []
        for row in rows:
            discount = str(row.get('ItemSaleEventDiscountType') or '').strip()
            if not discount:
                continue
            try:
                checks = int(float(row.get('UniqOrderId.OrdersCount', 0) or 0))
            except (TypeError, ValueError):
                continue
            out.append({'store': str(row.get('Store.Name') or '').strip(),
                        'day': row.get('OpenDate.Typed'), 'discount': discount, 'checks': checks})
        return out

    def get_new_loyalty_phones_by_store_day(self, date_from, date_to, bar_name=None):
        """Телефоны новых гостей по складу и дню - KPI «Новые карты лояльности» для бара.

        Правило «новый» то же, что у get_new_loyalty_cards_by_waiter: дата создания
        клиента (Delivery.CustomerCreatedDateTyped) внутри периода и заказ в периоде.
        Возвращаются телефоны, а не числа: гость с заказами в два дня - одна карта,
        вызывающая сторона считает уникальные телефоны за свои дни.

        Returns:
            [{'store', 'day', 'phone'}]; None - запрос не удался.
        """
        filters = self._sales_period_filters(date_from, date_to)
        filters["Delivery.CustomerCreatedDateTyped"] = {
            "filterType": "DateRange",
            "periodType": "CUSTOM",
            "from": f"{date_from}",
            "to": f"{date_to}"
        }
        rows = self._store_day_rows(
            'novye karty po skladam', ["Delivery.CustomerPhone"],
            ["UniqOrderId.OrdersCount"], filters, bar_name)
        if rows is None:
            return None
        return [{'store': str(row.get('Store.Name') or '').strip(), 'day': row.get('OpenDate.Typed'),
                 'phone': str(row.get('Delivery.CustomerPhone') or '').strip()}
                for row in rows if str(row.get('Delivery.CustomerPhone') or '').strip()]

    def get_cancelled_by_store_day(self, date_from, date_to, bar_name=None):
        """Отмены и возвраты по складу и дню - KPI «Отмены/возвраты» для бара.

        Фильтр и агрегат - как у _build_cancelled_orders_request (позиции, удалённые
        со списанием и без, агрегат OrderNum), только строки по складу и дню вместо
        сотрудника: сумма по бару та же, что сумма по его сотрудникам.

        Returns:
            [{'store', 'day', 'count'}]; None - запрос не удался.
        """
        filters = {
            "OpenDate.Typed": {
                "filterType": "DateRange",
                "periodType": "CUSTOM",
                "from": f"{date_from}",
                "to": f"{date_to}"
            },
            "DeletedWithWriteoff": {"filterType": "ExcludeValues", "values": ["NOT_DELETED"]},
        }
        rows = self._store_day_rows('otmeny po skladam', [], ["OrderNum"], filters, bar_name)
        if rows is None:
            return None
        out = []
        for row in rows:
            try:
                count = int(float(row.get('OrderNum', 0) or 0))
            except (TypeError, ValueError):
                continue
            out.append({'store': str(row.get('Store.Name') or '').strip(),
                        'day': row.get('OpenDate.Typed'), 'count': count})
        return out

    def get_dish_names(self, date_from, date_to):
        """Список проданных за период блюд — каталог для выбора в KPI-целях.

        Именно проданные позиции, а не вся номенклатура: настройка KPI идёт по
        DishName, и в списке должны быть ровно те написания, которыми блюда
        приходят в продажах (иначе фильтр запроса не совпадёт).

        Returns:
            [{'name': str, 'group': str, 'amount': float}] по убыванию продаж
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return []

        request = {
            "reportType": "SALES",
            "buildSummary": "false",
            "groupByRowFields": ["DishName", "DishGroup.TopParent"],
            "groupByColFields": [],
            "aggregateFields": ["DishAmountInt"],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        url = f"{self.api.base_url}/v2/reports/olap"
        try:
            response = requests.post(url, params={"key": self.token}, json=request,
                                     headers={"Content-Type": "application/json"},
                                     timeout=60)
            if response.status_code != 200:
                print(f"[ERROR] OLAP spisok blyud: HTTP {response.status_code}: {response.text[:300]}")
                return []
            rows = response.json().get('data', []) or []
        except Exception as e:
            print(f"[ERROR] OLAP spisok blyud: {e}")
            return []

        merged = {}
        for row in rows:
            name = (row.get('DishName') or '').strip()
            if not name:
                continue
            try:
                amount = float(row.get('DishAmountInt', 0) or 0)
            except (TypeError, ValueError):
                amount = 0.0
            item = merged.setdefault(name, {'name': name,
                                            'group': row.get('DishGroup.TopParent') or '',
                                            'amount': 0.0})
            item['amount'] += amount

        result = sorted(merged.values(), key=lambda d: (-d['amount'], d['name']))
        print(f"[OK] OLAP spisok blyud: {len(result)} poziciy za {date_from}..{date_to}")
        return result

    def debug_employee_field_names(self, date_from, date_to, employee_name):
        """
        Диагностика: пробует разные поля для группировки по сотруднику,
        чтобы найти правильное название поля для 'Авторизовал'.
        """
        if not self.token:
            return {}

        candidates = [
            "WaiterName",
            "OpenUser", "OpenUser.Name",
            "CloseUser", "CloseUser.Name",
            "Waiter", "Waiter.Name",
            "Employee", "Employee.Name",
            "AuthUser", "OrderCloseUser",
            "User", "User.Name",
        ]
        results = {}

        for field in candidates:
            request = {
                "reportType": "SALES",
                "groupByRowFields": [field],
                "groupByColFields": [],
                "aggregateFields": [
                    "UniqOrderId",
                    "UniqOrderId.OrdersCount",
                    "DishDiscountSumInt",
                ],
                "filters": {
                    "OpenDate.Typed": {
                        "filterType": "DateRange",
                        "periodType": "CUSTOM",
                        "from": date_from,
                        "to": date_to
                    },
                    "DeletedWithWriteoff": {"filterType": "IncludeValues", "values": ["NOT_DELETED"]},
                    "OrderDeleted": {"filterType": "IncludeValues", "values": ["NOT_DELETED"]}
                }
            }

            try:
                import requests as req
                response = req.post(
                    f"{self.api.base_url}/v2/reports/olap",
                    params={"key": self.token},
                    json=request,
                    headers={"Content-Type": "application/json"}
                )
                if response.status_code == 200:
                    data = response.json().get('data', [])
                    # Ищем запись для нашего сотрудника
                    found = False
                    for record in data:
                        name = record.get(field, '')
                        if employee_name.lower() in (str(name) or '').lower():
                            results[field] = {
                                'found': True,
                                'name_value': name,
                                'UniqOrderId.OrdersCount': record.get('UniqOrderId.OrdersCount'),
                                'DishDiscountSumInt': record.get('DishDiscountSumInt'),
                            }
                            found = True
                            break
                    if not found:
                        # Показываем все значения поля чтобы понять формат
                        results[field] = {
                            'found': False,
                            'total_records': len(data),
                            'all_values': [r.get(field) for r in data]
                        }
                else:
                    results[field] = {'error': f'HTTP {response.status_code}', 'detail': response.text[:200]}
            except Exception as e:
                results[field] = {'error': str(e)}

        return results

    def get_employee_daily_revenue(self, date_from, date_to):
        """
        Получить дневную выручку по каждому сотруднику.
        Группировка по AuthUser + OpenDate.Typed.

        Возвращает dict:
        {
            "Иван Петров": {
                "2026-01-05": 85000.0,
                "2026-01-06": 72000.0,
                ...
            }
        }
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu dnevnuyu vyruchku po sotrudnikam...")
        print(f"   Period: {date_from} - {date_to}")

        request = {
            "reportType": "SALES",
            "groupByRowFields": [
                "AuthUser",
                "OpenDate.Typed"
            ],
            "groupByColFields": [],
            "aggregateFields": [
                "DishDiscountSumInt"
            ],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(
                url,
                params=params,
                json=request,
                headers=headers,
                timeout=60
            )

            if response.status_code == 200:
                result = response.json()
                print(f"[OK] Dnevnaya vyruchka poluchena: {len(result.get('data', []))} zapisey")

                # Преобразуем в dict {name: {date: revenue}}
                employees_daily = {}
                for record in result.get('data', []):
                    waiter_name = record.get('AuthUser', '')
                    date_str = record.get('OpenDate.Typed', '')
                    revenue = float(record.get('DishDiscountSumInt', 0) or 0)

                    if waiter_name and date_str:
                        # Нормализуем дату (может прийти как "01.01.2026" или "2026-01-01")
                        if '.' in date_str:
                            parts = date_str.split('.')
                            if len(parts) == 3:
                                date_str = f"{parts[2]}-{parts[1]}-{parts[0]}"

                        if waiter_name not in employees_daily:
                            employees_daily[waiter_name] = {}
                        employees_daily[waiter_name][date_str] = revenue

                return employees_daily
            else:
                print(f"[ERROR] Oshibka: {response.status_code}")
                print(f"   Otvet: {response.text}")
                return None

        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    def get_store_daily_revenue(self, date_from, date_to):
        """
        Дневная выручка по точкам (для графика смен).
        Группировка Store.Name + OpenDate.Typed, агрегат DishDiscountSumInt —
        та же метрика «выручка», что на дашборде (get_all_sales_report),
        но без разреза по блюдам/заказам: 4 точки x дни = крошечный отчёт.

        Returns:
            {store_name: {"YYYY-MM-DD": revenue}} или None при ошибке.
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu dnevnuyu vyruchku po tochkam...")
        print(f"   Period: {date_from} - {date_to}")

        request = {
            "reportType": "SALES",
            "groupByRowFields": [
                "Store.Name",
                "OpenDate.Typed"
            ],
            "groupByColFields": [],
            "aggregateFields": [
                "DishDiscountSumInt"
            ],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(
                url,
                params=params,
                json=request,
                headers=headers,
                timeout=60
            )

            if response.status_code != 200:
                print(f"[ERROR] Oshibka: {response.status_code}")
                print(f"   Otvet: {response.text[:500]}")
                return None

            result = response.json()
            print(f"[OK] Dnevnaya vyruchka po tochkam: {len(result.get('data', []))} zapisey")

            stores_daily = {}
            for record in result.get('data', []):
                store_name = record.get('Store.Name', '')
                date_str = record.get('OpenDate.Typed', '')
                revenue = float(record.get('DishDiscountSumInt', 0) or 0)

                if not store_name or not date_str:
                    continue

                # Нормализуем дату (может прийти как "01.01.2026" или "2026-01-01")
                if '.' in date_str:
                    parts = date_str.split('.')
                    if len(parts) == 3:
                        date_str = f"{parts[2]}-{parts[1]}-{parts[0]}"

                store = stores_daily.setdefault(store_name, {})
                store[date_str] = store.get(date_str, 0.0) + revenue

            return stores_daily

        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    def get_new_loyalty_cards_by_waiter(self, date_from, date_to, bar_name=None):
        """
        Получить количество новых зарегистрированных карт лояльности по сотрудникам.

        Логика: если дата создания клиента попадает в выбранный период,
        значит клиент был зарегистрирован в этот период (по телефону).

        Args:
            date_from: str - начальная дата в формате YYYY-MM-DD
            date_to: str - конечная дата в формате YYYY-MM-DD
            bar_name: str - название бара или None для всех баров

        Returns:
            dict - {waiter_name: count_of_new_cards}, None при сбое
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu novye karty loyalnosti (po telefonu)...")
        print(f"   Period: {date_from} - {date_to}")

        # Запрос: группируем по официанту и телефону клиента,
        # фильтруем по дате создания клиента
        request = {
            "reportType": "SALES",
            "groupByRowFields": [
                "AuthUser",
                "Delivery.CustomerPhone"  # Телефон клиента (идентификатор карты лояльности)
            ],
            "groupByColFields": [],
            "aggregateFields": [
                "UniqOrderId.OrdersCount"
            ],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                # Фильтр: дата создания клиента в пределах периода
                "Delivery.CustomerCreatedDateTyped": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        if bar_name:
            request["filters"]["Store.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(
                url,
                params=params,
                json=request,
                headers=headers,
                timeout=60
            )

            if response.status_code == 200:
                result = _checked_olap(response.json(), 'Delivery.CustomerPhone')
                print("[OK] Danye po kartam loyalnosti polucheny!")

                # Считаем уникальные телефоны по сотрудникам
                waiter_cards = {}
                for record in result.get('data', []):
                    waiter_name = record.get('AuthUser', '')
                    phone = record.get('Delivery.CustomerPhone', '')

                    if waiter_name and phone:
                        if waiter_name not in waiter_cards:
                            waiter_cards[waiter_name] = set()
                        waiter_cards[waiter_name].add(phone)

                # Преобразуем set в count
                return {name: len(cards) for name, cards in waiter_cards.items()}
            else:
                print(f"[ERROR] Oshibka: {response.status_code}")
                return None

        except Exception as e:
            print(f"[ERROR] OLAP loyalty {type(e).__name__}")
            return None

    def get_new_guests_count(self, date_from, date_to, bar_name=None):
        """
        Количество НОВЫХ гостей за период — уникальные карты лояльности (по телефону),
        у которых дата создания клиента (Delivery.CustomerCreatedDateTyped) попадает
        в выбранный период.

        В отличие от get_new_loyalty_cards_by_waiter() (группировка по официанту, при
        суммировании возможен двойной учёт телефона между официантами), здесь телефоны
        считаются уникально суммарно.

        Returns:
            int - количество уникальных новых телефонов (новых карт)
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return 0

        request = {
            "reportType": "SALES",
            "groupByRowFields": ["Delivery.CustomerPhone"],
            "groupByColFields": [],
            "aggregateFields": ["UniqOrderId.OrdersCount"],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                # Дата создания клиента в пределах периода — признак "новый гость"
                "Delivery.CustomerCreatedDateTyped": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        if bar_name:
            request["filters"]["Store.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(url, params=params, json=request, headers=headers, timeout=60)
            if response.status_code == 200:
                phones = set()
                for record in response.json().get('data', []):
                    phone = record.get('Delivery.CustomerPhone', '')
                    if phone:
                        phones.add(phone)
                return len(phones)
            else:
                print(f"[ERROR] get_new_guests_count HTTP {response.status_code}")
                return 0
        except Exception as e:
            print(f"[ERROR] get_new_guests_count: {e}")
            return 0

    def get_discount_names(self, date_from, date_to):
        """
        Лёгкий OLAP запрос — только список названий скидок за период.
        Без деталей по блюдам/чекам/гостям — работает быстро.
        """
        if not self.token:
            return None

        print(f"\n[OLAP] Zaprashivayu spisok skidok...")
        print(f"   Period: {date_from} - {date_to}")

        request = {
            "reportType": "SALES",
            "groupByRowFields": ["ItemSaleEventDiscountType"],
            "groupByColFields": [],
            "aggregateFields": ["DishDiscountSumInt"],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(url, params=params, json=request, headers=headers, timeout=30)
            if response.status_code == 200:
                print("[OK] Spisok skidok poluchen!")
                return response.json()
            else:
                print(f"[ERROR] Oshibka: {response.status_code}")
                return None
        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    def get_discount_report(self, date_from, date_to, bar_name=None):
        """
        Получить OLAP отчет по скидкам с детализацией по гостям.

        Один запрос возвращает все данные: кто использовал какую скидку,
        какие блюда, суммы со скидкой и суммы скидок.

        Агрегация (визиты, суммы per customer) делается в Python.

        date_from: дата начала (строка 'YYYY-MM-DD')
        date_to: дата окончания (строка 'YYYY-MM-DD')
        bar_name: название бара (если None, то все бары)
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu otchet po skidkam...")
        print(f"   Period: {date_from} - {date_to}")
        if bar_name:
            print(f"   Bar: {bar_name}")
        else:
            print(f"   Bar: VSE")

        request = {
            "reportType": "SALES",
            "groupByRowFields": [
                "Store.Name",
                "Delivery.CustomerCardNumber",
                "Delivery.CustomerName",
                "OrderNum",
                "DishName",
                "ItemSaleEventDiscountType",
                "OpenDate.Typed"  # Дата визита для RFM-анализа
            ],
            "groupByColFields": [],
            "aggregateFields": [
                "DishDiscountSumInt",
                "DiscountSum"
            ],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        if bar_name:
            request["filters"]["Store.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(
                url,
                params=params,
                json=request,
                headers=headers,
                timeout=60
            )

            if response.status_code == 200:
                print("[OK] Otchet po skidkam uspeshno poluchen!")
                return response.json()
            else:
                print(f"[ERROR] Oshibka polucheniya otcheta: {response.status_code}")
                print(f"   Otvet servera: {response.text}")
                return None

        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    def get_rfm_report(self, date_from, date_to, bar_name=None):
        """
        Получить OLAP отчет для RFM-сегментации.

        Аналогичен get_discount_report, но без фильтра по ItemSaleEventDiscountType.
        Возвращает все транзакции гостей за период.

        date_from: дата начала (строка 'YYYY-MM-DD')
        date_to: дата окончания (строка 'YYYY-MM-DD')
        bar_name: название бара (если None, то все бары)
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None

        print(f"\n[OLAP] Zaprashivayu otchet dlya RFM...")
        print(f"   Period: {date_from} - {date_to}")
        if bar_name:
            print(f"   Bar: {bar_name}")
        else:
            print(f"   Bar: VSE")

        request = {
            "reportType": "SALES",
            "groupByRowFields": [
                "Store.Name",
                "Delivery.CustomerCardNumber",
                "Delivery.CustomerName",
                "OrderNum",
                "OpenDate.Typed"
            ],
            "groupByColFields": [],
            "aggregateFields": [
                "DishDiscountSumInt",
                "DiscountSum"
            ],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to}"
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"]
                }
            }
        }

        if bar_name:
            request["filters"]["Store.Name"] = {
                "filterType": "IncludeValues",
                "values": [bar_name]
            }

        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}

        try:
            response = requests.post(
                url,
                params=params,
                json=request,
                headers=headers,
                timeout=60
            )

            if response.status_code == 200:
                print("[OK] Otchet dlya RFM uspeshno poluchen!")
                return response.json()
            else:
                print(f"[ERROR] Oshibka polucheniya otcheta: {response.status_code}")
                print(f"   Otvet servera: {response.text}")
                return None

        except Exception as e:
            print(f"[ERROR] Oshibka: {e}")
            return None

    def _post_olap_with_retries(self, request_body, tag):
        """POST /v2/reports/olap с ретраями сетевых сбоев.

        Тот же паттерн, что в get_all_sales_report: 2 попытки, лёгкий backoff.
        Вызывается ТОЛЬКО из фонового синка гостей, поэтому таймаут 90 с
        (бюджет gunicorn --timeout здесь не ограничивает — HTTP-запроса нет).
        Возвращает list строк ответа или None при неудаче.
        """
        url = f"{self.api.base_url}/v2/reports/olap"
        params = {"key": self.token}
        headers = {"Content-Type": "application/json"}
        max_retries = 2
        for attempt in range(max_retries):
            try:
                response = requests.post(url, params=params, json=request_body,
                                         headers=headers, timeout=90)
                if response.status_code == 200:
                    return response.json().get('data', [])
                print(f"[ERROR] {tag}: HTTP {response.status_code}: {response.text[:300]}")
                return None
            except (requests.exceptions.ReadTimeout,
                    requests.exceptions.ConnectTimeout,
                    requests.exceptions.ConnectionError) as e:
                print(f"[WARN] {tag}: setevoy sboy na popitke {attempt + 1}: {e}")
                if attempt < max_retries - 1:
                    time.sleep(2 * (attempt + 1))
                else:
                    print(f"[ERROR] {tag}: sboy posle {max_retries} popytok")
                    return None
            except Exception as e:
                print(f"[ERROR] {tag}: {e}")
                return None
        return None

    def get_guest_receipts_month(self, date_from, date_to_excl):
        """Чеки гостей программы лояльности за период — уровень чека.

        Источник модуля «Аналитика гостей» (docs/guests.md). Одна строка ответа =
        один чек с опознанным гостем (карта лояльности проведена). Правая граница
        date_to_excl ЭКСКЛЮЗИВНАЯ (конвенция OpenDate.Typed DateRange).

        Гостевые поля Delivery.* заполнены только при проведённой карте
        (см. get_employee_discount_checks, проверено на живых данных 2026-06-17);
        строки без карты и телефона отбрасывает вызывающая сторона.
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None
        request_body = {
            "reportType": "SALES",
            "groupByRowFields": [
                "Store.Name",
                "Delivery.CustomerCardNumber",
                "Delivery.CustomerPhone",
                "Delivery.CustomerName",
                "Delivery.CustomerCreatedDateTyped",
                "OrderNum",
                "OpenDate.Typed",
            ],
            "groupByColFields": [],
            "aggregateFields": ["DishDiscountSumInt", "DiscountSum", "DishSumInt"],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to_excl}",
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"],
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"],
                },
            },
        }
        return self._post_olap_with_retries(
            request_body, f"guest_receipts {date_from}..{date_to_excl}")

    def get_guest_receipt_items_month(self, date_from, date_to_excl):
        """Позиции чеков гостей за период — уровень позиции (блюдо в чеке).

        Источник товарных отчётов модуля «Аналитика гостей». Привязка позиции
        к гостю делается вызывающей стороной по (дата, бар, номер чека, карта) —
        чек с той же картой всегда присутствует в get_guest_receipts_month
        того же месяца. Правая граница ЭКСКЛЮЗИВНАЯ.
        """
        if not self.token:
            print("[ERROR] Snachala nuzhno podklyuchitsya (vizovite connect())")
            return None
        request_body = {
            "reportType": "SALES",
            "groupByRowFields": [
                "Store.Name",
                "Delivery.CustomerCardNumber",
                "OrderNum",
                "OpenDate.Typed",
                "DishName",
            ],
            "groupByColFields": [],
            "aggregateFields": ["DishAmountInt", "DishDiscountSumInt"],
            "filters": {
                "OpenDate.Typed": {
                    "filterType": "DateRange",
                    "periodType": "CUSTOM",
                    "from": f"{date_from}",
                    "to": f"{date_to_excl}",
                },
                "DeletedWithWriteoff": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"],
                },
                "OrderDeleted": {
                    "filterType": "IncludeValues",
                    "values": ["NOT_DELETED"],
                },
            },
        }
        return self._post_olap_with_retries(
            request_body, f"guest_items {date_from}..{date_to_excl}")


# Тестовый запуск
if __name__ == "__main__":
    print("🍺 Тестируем получение OLAP отчета по пиву\n")
    
    # Создаем объект для работы с отчетами
    olap = OlapReports()
    
    # Подключаемся
    if not olap.connect():
        print("❌ Не удалось подключиться к API")
        exit()
    
    # Запрашиваем отчет за последние 30 дней (московское время)
    moscow_tz = ZoneInfo("Europe/Moscow")
    now_moscow = datetime.now(moscow_tz)
    date_to = now_moscow.strftime("%Y-%m-%d")
    date_from = (now_moscow - timedelta(days=30)).strftime("%Y-%m-%d")
    
    # Получаем отчет
    report_data = olap.get_beer_sales_report(date_from, date_to)
    
    if report_data:
        # Сохраняем в файл для просмотра
        with open("beer_report.json", "w", encoding="utf-8") as f:
            json.dump(report_data, f, indent=2, ensure_ascii=False)
        print("\n📄 Отчет сохранен в файл: beer_report.json")
        print("   Откройте его чтобы посмотреть структуру данных")
        
        # Покажем первые несколько записей
        if "data" in report_data and len(report_data["data"]) > 0:
            print(f"\n📊 Получено записей: {len(report_data['data'])}")
            print("\nПервые 3 записи:")
            for i, record in enumerate(report_data["data"][:3], 1):
                print(f"\n{i}. {record}")
    
    # Отключаемся
    olap.disconnect()
    print("\n✅ Готово!")
