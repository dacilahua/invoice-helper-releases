# 报销助手 (Invoice Helper)

一款面向 macOS 的轻量级报销整理工具，支持**个人报销**与**媒体报销**双模式：拖入或点击选择文件夹，自动识别电子发票、滴滴行程单与支付截图，一键生成财务标准 Excel 明细表与单/双面合并打印 PDF。

## 核心功能

- **个人报销一键整理**
  - 自动按项目分组汇总：交通费（滴滴）、餐补（按行程天数自动计算限额与缺票）、客户招待、快递、活动与其他费用
  - 自动 OCR 识别付款截图/水单，实报金额取票面与实付较小值；支持扫描件 PDF OCR 兜底
  - 生成标准 3-Sheet 交付表（使用说明 + 费用报销明细表 + 审阅辅助材料夹，自动修正照片方向并嵌入多页 PDF 附件）
  - 自动生成单面（普通发票）与双面长边（滴滴发票 + 对应行程单，自动补空白页对齐正反面）打印文件包
- **媒体报销一键整理**
  - 自动扫描文件夹内发票、行程单及汇总表，去重完整发票号并校验金额/类别/行程单配对
  - 默认极简一键导出，也可随时点「核对明细」查看异常项、双击修改或打开原票
  - 同步生成媒体报销明细表与打印文件包
- **飞书电子表格一键同步（可选）**
  - 在「设置 → 飞书同步」中导入团队配置码并浏览器授权登录一次，个人/媒体报销整理完成后即可一键核对并同步到团队飞书电子表格
  - 支持写前自动查重、同批滴滴行程反推无地址餐饮票开票地区、原始发票/行程单原生单元格附件上传、多人并发原子追加（不覆盖、不错行）与回读核验
- **可自定义配置（支持跨团队分享）**
  - 点击主窗口底部「设置」即可编辑默认报销人、办公城市、餐补标准、财务联系人、票据补充备注、默认媒介联系人、对客结算标准与飞书同步配置，所有信息仅保存在本机

## 本地运行与测试

```bash
python3 -m pip install -r requirements.txt
python3 main.py
```

运行单元测试：

```bash
python3 -m unittest discover -s tests -v
```

## 打包 macOS 应用

### Apple Silicon (arm64)
```bash
bash build_app.sh
```
默认输出到上一级目录（可通过 `OUTPUT_DIR=/path/to/dir` 覆盖）。

### Intel Mac (x86_64 / macOS Monterey+)
```bash
arch -x86_64 python3 -m venv /tmp/invoice-helper-intel-venv
arch -x86_64 /tmp/invoice-helper-intel-venv/bin/python -m pip install --only-binary=:all: -r requirements-monterey.txt
TARGET_ARCH=x86_64 PYTHON_BIN=/tmp/invoice-helper-intel-venv/bin/python bash build_app.sh
```
