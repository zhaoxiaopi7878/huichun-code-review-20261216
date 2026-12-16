CREATE TABLE IF NOT EXISTS collected_products (
    RecordNumber INT UNSIGNED NOT NULL,
    MallId BIGINT UNSIGNED NOT NULL,
    ProductId BIGINT UNSIGNED NOT NULL,
    ProductName MEDIUMTEXT,
    ProductEnName MEDIUMTEXT,
    ProductSkcId MEDIUMTEXT,
    GoodsId MEDIUMTEXT,
    CategoryPath MEDIUMTEXT,
    LeafCategoryId MEDIUMTEXT,
    MainImageUrl MEDIUMTEXT,
    TotalSalesVolume BIGINT,
    SkcStatus INT,
    OriginCountry MEDIUMTEXT,
    OriginCountryCode MEDIUMTEXT,
    OriginRegion MEDIUMTEXT,
    OriginRegionId MEDIUMTEXT,
    ManufacturingCountryCodes MEDIUMTEXT,
    InventoryRegion MEDIUMTEXT,
    RestrictedSites MEDIUMTEXT,
    RestrictedPgSites MEDIUMTEXT,
    PRIMARY KEY (MallId, ProductId, RecordNumber)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS collected_skus (
    MallId BIGINT UNSIGNED NOT NULL,
    SheetRow INT UNSIGNED NOT NULL,
    RecordNumber INT UNSIGNED NOT NULL,
    ProductId BIGINT UNSIGNED NOT NULL,
    ProductSkcId MEDIUMTEXT,
    ProductSkuId MEDIUMTEXT,
    Specifications MEDIUMTEXT,
    SupplierPriceMinorUnits BIGINT,
    Currency MEDIUMTEXT,
    ExternalCode MEDIUMTEXT,
    ThumbnailUrl MEDIUMTEXT,
    PackageLengthMm DOUBLE,
    PackageWidthMm DOUBLE,
    PackageHeightMm DOUBLE,
    GrossWeightG DOUBLE,
    NetWeightG DOUBLE,
    PRIMARY KEY (MallId, ProductId, RecordNumber, SheetRow),
    FOREIGN KEY (MallId, ProductId, RecordNumber)
        REFERENCES collected_products (MallId, ProductId, RecordNumber) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS collected_attributes (
    MallId BIGINT UNSIGNED NOT NULL,
    SheetRow INT UNSIGNED NOT NULL,
    RecordNumber INT UNSIGNED NOT NULL,
    ProductId BIGINT UNSIGNED NOT NULL,
    AttributeName MEDIUMTEXT,
    AttributeValue MEDIUMTEXT,
    Unit MEDIUMTEXT,
    NumericInput MEDIUMTEXT,
    ExtendedValue MEDIUMTEXT,
    PropertyId MEDIUMTEXT,
    ValueId MEDIUMTEXT,
    ReferencePropertyId MEDIUMTEXT,
    TemplatePropertyId MEDIUMTEXT,
    AttributeSource MEDIUMTEXT,
    PRIMARY KEY (MallId, ProductId, RecordNumber, SheetRow),
    FOREIGN KEY (MallId, ProductId, RecordNumber)
        REFERENCES collected_products (MallId, ProductId, RecordNumber) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS collected_images (
    MallId BIGINT UNSIGNED NOT NULL,
    SheetRow INT UNSIGNED NOT NULL,
    RecordNumber INT UNSIGNED NOT NULL,
    ProductId BIGINT UNSIGNED NOT NULL,
    ImageOrder INT UNSIGNED,
    ImageName MEDIUMTEXT,
    Role MEDIUMTEXT,
    SaveOrder INT UNSIGNED,
    CarouselOrder INT UNSIGNED,
    FilePath MEDIUMTEXT,
    SourceUrl MEDIUMTEXT,
    SkcId MEDIUMTEXT,
    SkuId MEDIUMTEXT,
    SHA256 CHAR(64),
    PRIMARY KEY (MallId, ProductId, RecordNumber, SheetRow),
    FOREIGN KEY (MallId, ProductId, RecordNumber)
        REFERENCES collected_products (MallId, ProductId, RecordNumber) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS collected_raw_records (
    MallId BIGINT UNSIGNED NOT NULL,
    SheetRow INT UNSIGNED NOT NULL,
    RecordNumber INT UNSIGNED NOT NULL,
    ProductId BIGINT UNSIGNED NOT NULL,
    PartNumber INT UNSIGNED NOT NULL,
    RecordJson MEDIUMTEXT NOT NULL,
    PRIMARY KEY (MallId, ProductId, RecordNumber, SheetRow),
    FOREIGN KEY (MallId, ProductId, RecordNumber)
        REFERENCES collected_products (MallId, ProductId, RecordNumber) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
