当然可以！下面是用 Python 读取 CSV 并统计每列平均值的示例：

```python
import csv
from statistics import mean

with open("data.csv", newline="", encoding="utf-8") as f:
    rows = list(csv.DictReader(f))

for column in rows[0]:
    values = [float(r[column]) for r in rows if r[column]]
    print(column, mean(values))
```

说明：

1. `csv.DictReader` 会把每一行读成字典，键是表头；
2. 空值会被跳过，避免 `float("")` 报错；
3. 如果文件很大，可以改用 pandas 的 `read_csv`，速度更快。

注意：这个函数不能处理非数字列，遇到文字列会抛出 ValueError，需要先过滤。
