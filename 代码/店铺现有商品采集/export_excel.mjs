import { createReadStream } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

const require = createRequire(import.meta.url);
const library = require.resolve("@oai/artifact-tool", {
  paths: [dirname(process.execPath), dirname(require.resolve("./export_excel.mjs"))],
});
const { Workbook, SpreadsheetFile } = await import(pathToFileURL(library).href);
const [source, target, mallId] = process.argv.slice(2);
const workbook = Workbook.create();

// Write in blocks so large collections do not need a second in-memory copy.
function table(name, headers, widths) {
  const sheet = workbook.worksheets.add(name);
  const header = sheet.getRangeByIndexes(0, 0, 1, headers.length);
  header.values = [headers];
  header.format.fill = "#21485A";
  header.format.font = { bold: true, color: "#FFFFFF" };
  header.format.rowHeight = 24;
  widths.forEach((width, i) => {
    sheet.getRangeByIndexes(0, i, 1, 1).format.columnWidth = width;
  });
  sheet.freezePanes.freezeRows(1);
  let offset = 1;
  const pending = [];
  function flush() {
    if (!pending.length) return;
    if (offset + pending.length > 1048576) throw new Error(name + " exceeds Excel's row limit");
    sheet.getRangeByIndexes(offset, 0, pending.length, headers.length).values = pending;
    offset += pending.length;
    pending.length = 0;
  }
  function add(values) {
    pending.push(values.map(v => v ?? null));
    if (pending.length >= 256) flush();
  }
  return { add, flush };
}

const products = table("Products",
  ["RecordNumber", "MallId", "ProductId", "ProductName", "ProductEnName", "ProductSkcId",
   "GoodsId", "CategoryPath", "LeafCategoryId", "MainImageUrl", "TotalSalesVolume", "SkcStatus",
   "OriginCountry", "OriginCountryCode", "OriginRegion", "OriginRegionId", "ManufacturingCountryCodes",
   "InventoryRegion", "RestrictedSites", "RestrictedPgSites"],
  [16, 22, 22, 38, 36, 22, 22, 58, 20, 50, 21, 16, 18, 20, 18, 22, 30, 24, 48, 48]);
const skus = table("SKUs",
  ["RecordNumber", "ProductId", "ProductSkcId", "ProductSkuId", "Specifications",
   "SupplierPriceMinorUnits", "Currency", "ExternalCode", "ThumbnailUrl",
   "PackageLengthMm", "PackageWidthMm", "PackageHeightMm", "GrossWeightG", "NetWeightG"],
  [16, 22, 22, 22, 34, 27, 14, 20, 55, 23, 23, 23, 20, 20]);
const attributes = table("Attributes",
  ["RecordNumber", "ProductId", "AttributeName", "AttributeValue", "Unit", "NumericInput",
   "ExtendedValue", "PropertyId", "ValueId", "ReferencePropertyId", "TemplatePropertyId", "AttributeSource"],
  [16, 22, 30, 55, 14, 18, 26, 20, 20, 22, 22, 28]);
const images = table("Images",
  ["RecordNumber", "ProductId", "ImageOrder", "ImageName", "Role", "SaveOrder", "CarouselOrder",
   "FilePath", "SourceUrl", "SkcId", "SkuId", "SHA256"],
  [16, 22, 15, 20, 18, 15, 18, 65, 55, 22, 22, 70]);
const raw = table("RawRecords", ["RecordNumber", "ProductId", "PartNumber", "RecordJson"],
  [16, 22, 16, 78]);

let recordNumber = 0;
const input = createInterface({ input: createReadStream(source, "utf8"), crlfDelay: Infinity });
for await (const line of input) {
  if (!line.trim()) continue;
  // IDs are text in Excel. Preserve long integer literals before JS rounds them.
  const row = JSON.parse(line, (key, value, context) =>
    typeof value === "number" && (/id$/i.test(key) || !Number.isSafeInteger(value) && Number.isInteger(value))
      ? context.source : value);
  recordNumber++;
  const categories = Object.entries(row.categories ?? {})
    .filter(([key, cat]) => /^cat\d+$/.test(key) && cat?.catName)
    .sort(([a], [b]) => Number(a.slice(3)) - Number(b.slice(3)))
    .map(([, cat]) => cat.catName).join(" > ");
  const key = [recordNumber, row.productId];
  const detail = row.productDetail ?? {};
  const sale = detail.productSaleExtAttr ?? {};
  const origin = detail.productWhExtAttr?.productOrigin ?? {};
  const siteNames = sites => sites?.map(s => s.siteName ?? s.siteId).join(", ");
  const dimensionSkus = new Map((detail.productSkcList ?? []).flatMap(
    skc => (skc.productSkuList ?? []).map(sku => [sku.productSkuId, sku])));
  products.add([recordNumber, mallId, row.productId, row.productName, row.productEnName,
    row.productSkcId, row.goodsId, categories, row.leafCat?.catId, row.mainImageUrl,
    row.productTotalSalesVolume, row.skcStatus, row.originLabels?.country ?? origin.countryName,
    origin.countryShortName, row.originLabels?.region, origin.region2Id,
    sale.manufacturingLocation?.region1ShortNames?.join(", "),
    sale.inventoryRegion == null ? null : JSON.stringify(sale.inventoryRegion),
    siteNames(row.bannedSite?.sites), siteNames(row.bannedSite?.pgSites)]);
  const propKey = prop => JSON.stringify(Object.entries(prop).sort(([a], [b]) => a.localeCompare(b)));
  const listProps = (row.productProperties ?? []).map(prop => ({ prop, key: propKey(prop) }));
  function addProperty(prop, source) {
    attributes.add([...key, prop.propName, prop.propValue, prop.valueUnit, prop.numberInputValue,
      prop.valueExtendInfo, prop.pid, prop.vid, prop.refPid, prop.templatePid, source]);
  }
  for (const prop of detail.productPropertyList ?? []) {
    const id = propKey(prop);
    const match = listProps.findIndex(item => item.key === id);
    addProperty(prop, match < 0 ? "商品详情" : "商品列表、商品详情");
    if (match >= 0) listProps.splice(match, 1);
  }
  for (const { prop } of listProps) addProperty(prop, "商品列表");
  for (const sku of row.productSkuSummaries ?? []) {
    const specs = (sku.productSkuSpecList ?? []).map(s => [s.parentSpecName, s.specName]
      .filter(Boolean).join("=")).join(", ");
    const wh = dimensionSkus.get(sku.productSkuId)?.productSkuWhExtAttr ?? sku.productSkuWhExtAttr ?? {};
    const size = wh.productSkuVolume ?? {};
    const grams = weight => weight?.value == null ? null : weight.value / 1000;
    skus.add([...key, row.productSkcId, sku.productSkuId, specs, sku.supplierPrice,
      sku.currencyType, sku.extCode, sku.thumbUrl, size.len, size.width, size.height,
      grams(wh.productSkuWeight), grams(wh.productSkuNetWeight)]);
  }
  for (const image of row.collectedImages ?? []) {
    images.add([...key, image.imageOrder, image.imageName, image.role, image.saveOrder,
      image.carouselOrder, image.file, image.url, image.skcId, image.skuId, image.sha256]);
  }
  // Split below Excel's 32,767-character limit without breaking surrogate pairs.
  let part = 1;
  for (let start = 0; start < line.length;) {
    let end = Math.min(start + 30000, line.length);
    if (/[\uD800-\uDBFF]/.test(line[end - 1])) end--;
    raw.add([...key, part++, line.slice(start, end)]);
    start = end;
  }
}
for (const tab of [products, skus, attributes, images, raw]) tab.flush();
const output = await SpreadsheetFile.exportXlsx(workbook);
await output.save(resolve(target));
