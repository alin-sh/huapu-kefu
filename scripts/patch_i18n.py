"""为 i18n.js 批量补充新键：matrixTitle / faceCta / fieldsTitle /
industryAsk / industryLoading / industryFailed。

用法：python scripts/patch_i18n.py
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(ROOT, "frontend", "i18n.js")

# 语言 -> (matrixTitle, faceCta, fieldsTitle, industryAsk, industryLoading, industryFailed)
NEW = {
    "zh-CN": ("六大产品线矩阵", "咨询此产品", "八大应用领域", "咨询该领域方案", "正在加载行业方案…", "行业方案加载失败"),
    "zh-TW": ("六大產品線矩陣", "諮詢此產品", "八大應用領域", "諮詢該領域方案", "正在載入行業方案…", "行業方案載入失敗"),
    "en": ("Product Matrix", "Ask about this product", "Eight Application Fields",
           "Ask about solutions", "Loading industry solutions…", "Failed to load solutions"),
    "ja": ("6製品ライン マトリクス", "この製品を質問", "8つの応用分野",
           "分野のソリューションを質問", "分野別に読み込み中…", "読み込みに失敗しました"),
    "ko": ("6개 제품 라인 매트릭스", "이 제품 문의하기", "8개 응용 분야",
           "분야별 솔루션 문의", "분야별 솔루션 불러오는 중…", "불러오지 못했습니다"),
    "fr": ("Matrice des 6 gammes", "Demander des infos", "Huit domaines d'application",
           "Demander des solutions", "Chargement des solutions…", "Échec du chargement"),
    "de": ("Produktmatrix 6 Linien", "Produkt anfragen", "Acht Anwendungsfelder",
           "Lösungen anfragen", "Lösungen werden geladen…", "Laden fehlgeschlagen"),
    "es": ("Matriz de 6 líneas", "Consultar este producto", "Ocho campos de aplicación",
           "Consultar soluciones", "Cargando soluciones…", "Error al cargar"),
    "ru": ("Матрица 6 продуктовых линеек", "Запросить о продукте", "8 областей применения",
           "Запросить решения", "Загрузка решений…", "Не удалось загрузить"),
}

KEYS = ["matrixTitle", "faceCta", "fieldsTitle", "industryAsk", "industryLoading", "industryFailed"]


def main():
    src = open(PATH, encoding="utf-8").read()
    lines = src.split("\n")
    out = []
    current = None
    for line in lines:
        m = re.match(r'\s*"([a-zA-Z-]+)":\s*\{', line)
        if m:
            current = m.group(1)
        out.append(line)
        # 在每个语言块内找到 tip3d 行，在其后插入新键
        if current in NEW and "tip3d:" in line:
            vals = NEW[current]
            for key, val in zip(KEYS, vals):
                out.append(f'    {key}: "{val}",')
    result = "\n".join(out)
    open(PATH, "w", encoding="utf-8").write(result)

    # 校验
    for lang, vals in NEW.items():
        for key, val in zip(KEYS, vals):
            if f'{key}: "{val}"' not in result:
                print("MISSING", lang, key)
    print("done, lines", len(out))


if __name__ == "__main__":
    main()
