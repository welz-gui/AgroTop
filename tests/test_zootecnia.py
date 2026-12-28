import unittest
from datetime import date
from unittest.mock import patch

from services.zootecnia import (
    get_age_category,
    get_age_display,
    get_age_months,
    calculate_gmd_total,
    calculate_gmd_total_bulk,
    estimate_weight_by_measurement,
    kg_to_arrobas,
)


class TestZootecniaGetAgeDisplay(unittest.TestCase):

    @patch("services.zootecnia.get_age_months")
    def test_plural_years_only(self, mock_get_age_months):
        mock_get_age_months.return_value = 24
        animal = {"birth_date": "2021-01-01"}
        result = get_age_display(animal)
        self.assertEqual(result, "2 anos")

    @patch("services.zootecnia.get_age_months")
    def test_singular_year_only(self, mock_get_age_months):
        mock_get_age_months.return_value = 12
        animal = {"birth_date": "2022-01-01"}
        result = get_age_display(animal)
        self.assertEqual(result, "1 ano")

    @patch("services.zootecnia.get_age_months")
    def test_plural_months_only(self, mock_get_age_months):
        mock_get_age_months.return_value = 2
        animal = {"birth_date": "2023-01-01"}
        result = get_age_display(animal)
        self.assertEqual(result, "2 meses")

    @patch("services.zootecnia.get_age_months")
    def test_singular_month_only(self, mock_get_age_months):
        mock_get_age_months.return_value = 1
        animal = {"birth_date": "2023-01-01"}
        result = get_age_display(animal)
        self.assertEqual(result, "1 mes")

    @patch("services.zootecnia.get_age_months")
    def test_no_birth_date_returns_dash(self, mock_get_age_months):
        mock_get_age_months.return_value = None
        animal = {}
        result = get_age_display(animal)
        self.assertEqual(result, "—")
        mock_get_age_months.assert_called_once_with(None)

    @patch("services.zootecnia.get_age_months")
    def test_years_and_months_display(self, mock_get_age_months):
        mock_get_age_months.return_value = 27  # 2 years and 3 months
        animal = {"birth_date": "2021-01-01"}
        result = get_age_display(animal)
        self.assertEqual(result, "2a 3m")
        mock_get_age_months.assert_called_once_with("2021-01-01")

    @patch("services.zootecnia.get_age_months")
    def test_exactly_one_year(self, mock_get_age_months):
        mock_get_age_months.return_value = 12
        animal = {"birth_date": "2022-01-01"}
        result = get_age_display(animal)
        self.assertEqual(result, "1 ano")

    @patch("services.zootecnia.get_age_months")
    def test_multiple_years(self, mock_get_age_months):
        mock_get_age_months.return_value = 24
        animal = {"birth_date": "2021-01-01"}
        result = get_age_display(animal)
        self.assertEqual(result, "2 anos")

    @patch("services.zootecnia.get_age_months")
    def test_exactly_one_month(self, mock_get_age_months):
        mock_get_age_months.return_value = 1
        animal = {"birth_date": "2023-01-01"}
        result = get_age_display(animal)
        self.assertEqual(result, "1 mes")

    @patch("services.zootecnia.get_age_months")
    def test_multiple_months(self, mock_get_age_months):
        mock_get_age_months.return_value = 5
        animal = {"birth_date": "2023-01-01"}
        result = get_age_display(animal)
        self.assertEqual(result, "5 meses")

    @patch("services.zootecnia.get_age_months")
    def test_zero_months(self, mock_get_age_months):
        mock_get_age_months.return_value = 0
        animal = {"birth_date": "2024-01-01"}
        result = get_age_display(animal)
        self.assertEqual(result, "0 meses")

    @patch("services.zootecnia.get_age_months")
    def test_estimated_age_suffix(self, mock_get_age_months):
        mock_get_age_months.return_value = 24
        animal = {"birth_date": "2021-01-01", "birth_estimated": True}
        result = get_age_display(animal)
        self.assertEqual(result, "2 anos (est.)")

    @patch("services.zootecnia.get_age_months")
    def test_estimated_age_suffix_with_months(self, mock_get_age_months):
        mock_get_age_months.return_value = 15
        animal = {"birth_date": "2022-01-01", "birth_estimated": True}
        result = get_age_display(animal)
        self.assertEqual(result, "1a 3m (est.)")


class TestZootecniaGetAgeMonths(unittest.TestCase):
    def test_no_birth_date_returns_none(self):
        self.assertIsNone(get_age_months(None))
        self.assertIsNone(get_age_months(""))

    def test_invalid_date_format_returns_none(self):
        self.assertIsNone(get_age_months("invalid-date"))
        self.assertIsNone(get_age_months("01/01/2021"))
        self.assertIsNone(get_age_months("2021-13-45"))
        self.assertIsNone(get_age_months("2021-02-29"))

    def test_type_error_returns_none(self):
        self.assertIsNone(get_age_months(123))

    @patch("services.zootecnia.date")
    def test_age_months_calculation(self, mock_date):
        # Set today's date to a fixed value for deterministic testing
        mock_date.today.return_value = date(2023, 4, 15)
        # Mock side_effect for datetime.date so it works normally for strptime inside get_age_months
        # actually, zootecnia imports datetime directly so this mock shouldn't break strptime

        # Exact months
        self.assertEqual(get_age_months("2023-04-10"), 0)
        self.assertEqual(get_age_months("2023-03-15"), 1)
        self.assertEqual(get_age_months("2023-03-16"), 0)

        # Exact years
        self.assertEqual(get_age_months("2022-04-15"), 12)

        # Years and months
        self.assertEqual(get_age_months("2021-01-15"), 27)

        # Date in the future (months_between should return 0)
        self.assertEqual(get_age_months("2023-05-15"), 0)


class TestZootecniaCalculateGMDTotal(unittest.TestCase):
    ANIMAL = {"id": "1", "entry_date": "2024-01-01", "entry_weight": 200.0}

    def _p(self, data, peso, metodo="pesado"):
        return {"weigh_date": data, "weight": peso, "method": metodo}

    def test_entrada_ate_a_ultima_pesagem(self):
        pesagens = [self._p("2024-01-10", 300.0), self._p("2024-01-01", 200.0)]
        self.assertAlmostEqual(calculate_gmd_total(self.ANIMAL, pesagens), 11.111, places=3)

    def test_sem_pesagem_depois_da_entrada(self):
        self.assertIsNone(calculate_gmd_total(self.ANIMAL, []))
        self.assertIsNone(calculate_gmd_total(self.ANIMAL, [self._p("2024-01-01", 200.0)]))

    def test_pesagem_anterior_a_entrada_nao_conta(self):
        self.assertIsNone(calculate_gmd_total(self.ANIMAL, [self._p("2023-12-01", 150.0)]))

    def test_estimativas_nao_contam(self):
        pesagens = [self._p("2024-01-10", 300.0, "estimado"), self._p("2024-01-11", 300.0, "medicao")]
        self.assertIsNone(calculate_gmd_total(self.ANIMAL, pesagens))

    def test_dado_invalido(self):
        self.assertIsNone(calculate_gmd_total(self.ANIMAL, [self._p("2024-01-10", "300")]))
        self.assertIsNone(calculate_gmd_total({**self.ANIMAL, "entry_date": "x"}, []))
        self.assertIsNone(calculate_gmd_total(None, []))


class TestZootecniaCalculateGMDTotalBulk(unittest.TestCase):
    def test_um_resultado_por_animal(self):
        animais = [{"id": "1", "entry_date": "2024-01-01", "entry_weight": 200.0},
                   {"id": "2", "entry_date": "2024-01-05", "entry_weight": 350.0}]
        pesagens = {"1": [{"weigh_date": "2024-01-10", "weight": 290.0}]}
        self.assertEqual(calculate_gmd_total_bulk(animais, pesagens), {"1": 10.0, "2": None})


class TestZootecniaEstimateWeight(unittest.TestCase):
    def test_zero_or_negative_measurements(self):
        # Test girth_cm <= 0
        self.assertEqual(estimate_weight_by_measurement(0, 100), 0.0)
        self.assertEqual(estimate_weight_by_measurement(-10, 100), 0.0)

        # Test length_cm <= 0
        self.assertEqual(estimate_weight_by_measurement(100, 0), 0.0)
        self.assertEqual(estimate_weight_by_measurement(100, -10), 0.0)

        # Test both <= 0
        self.assertEqual(estimate_weight_by_measurement(0, 0), 0.0)
        self.assertEqual(estimate_weight_by_measurement(-10, -10), 0.0)

    def test_valid_measurements(self):
        # Calculation: (100^2 * 100) / 10838 = 1000000 / 10838 = 92.26... -> 92.3
        self.assertEqual(estimate_weight_by_measurement(100, 100), 92.3)

        # Calculation: (150^2 * 150) / 10838 = 3375000 / 10838 = 311.404... -> 311.4
        self.assertEqual(estimate_weight_by_measurement(150, 150), 311.4)

        # Calculation: (200^2 * 160) / 10838 = 6400000 / 10838 = 590.51... -> 590.5
        self.assertEqual(estimate_weight_by_measurement(200, 160), 590.5)

    def test_float_measurements(self):
        # Calculation: (100.5^2 * 105.2) / 10838 = (10100.25 * 105.2) / 10838 = 1062546.3 / 10838 = 98.03... -> 98.0
        self.assertEqual(estimate_weight_by_measurement(100.5, 105.2), 98.0)


class TestZootecniaKgToArrobas(unittest.TestCase):
    def test_default_yield(self):
        # 300 kg * 0.52 / 15.0 = 10.4
        self.assertEqual(kg_to_arrobas(300), 10.4)

        # 450 kg * 0.52 / 15.0 = 15.6
        self.assertEqual(kg_to_arrobas(450), 15.6)

    def test_custom_yield(self):
        # 300 kg * 0.50 / 15.0 = 10.0
        self.assertEqual(kg_to_arrobas(300, yield_=0.50), 10.0)

    def test_zero_weight(self):
        self.assertEqual(kg_to_arrobas(0), 0.0)

    def test_rounding(self):
        # 333 kg * 0.52 / 15.0 = 11.544 -> 11.54
        self.assertEqual(kg_to_arrobas(333), 11.54)

        # 334 kg * 0.52 / 15.0 = 11.578666... -> 11.58
        self.assertEqual(kg_to_arrobas(334), 11.58)

class TestZootecniaGetAgeCategory(unittest.TestCase):
    @patch("services.zootecnia.get_age_months")
    def test_get_age_category_none(self, mock_get_age_months):
        mock_get_age_months.return_value = None
        self.assertEqual(get_age_category(None), "Sem idade")

    @patch("services.zootecnia.get_age_months")
    def test_get_age_category_up_to_12(self, mock_get_age_months):
        mock_get_age_months.return_value = 12
        self.assertEqual(get_age_category("2023-01-01"), "Até 12 meses")

    @patch("services.zootecnia.get_age_months")
    def test_get_age_category_13_to_24(self, mock_get_age_months):
        mock_get_age_months.return_value = 24
        self.assertEqual(get_age_category("2022-01-01"), "13 a 24 meses")

    @patch("services.zootecnia.get_age_months")
    def test_get_age_category_25_to_36(self, mock_get_age_months):
        mock_get_age_months.return_value = 36
        self.assertEqual(get_age_category("2021-01-01"), "25 a 36 meses")

    @patch("services.zootecnia.get_age_months")
    def test_get_age_category_over_36(self, mock_get_age_months):
        mock_get_age_months.return_value = 48
        self.assertEqual(get_age_category("2020-01-01"), "+ de 36 meses")
