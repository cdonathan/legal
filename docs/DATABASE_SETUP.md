# Database Setup for AI Attorney Testing

The AI Attorney test environment uses a local SQLite database (`provisions.db`) as a stand-in for the production SQL Server database. To test accurately against the real SeedJura database, the following tables and data are required.

## Required Tables

The AI Attorney API queries three tables from the `SeedJuraTech` database:

### 1. `dbo.PROV_REPOSITORY` (1,807 rows in test)

This is the main provisions/clauses table.

```sql
CREATE TABLE dbo.PROV_REPOSITORY (
    ID              INT PRIMARY KEY,
    CATEGORY_ID     INT NOT NULL,          -- Category: 20=Body, 40=Defined Terms, etc.
    FORM_TYPE       CHAR(5) NOT NULL,      -- e.g. 'NDA  ', 'PSA  ', 'LEASE' (right-padded to 5)
    FORM_SUB_TYPE   VARCHAR(10),           -- Sub-type code (e.g. 'CLOSE', 'PROR', 'RNW')
    RISK_LEVEL      INT NOT NULL,          -- 1=low, 2=medium, 3=high
    PRI_PARTY       VARCHAR(50),           -- Primary party (e.g. 'Buyer', 'Seller', '')
    PROV_DESC       VARCHAR(500),          -- Human-readable provision description
    HTML_DATA       VARCHAR(MAX),          -- Full HTML content of the provision
    PROV_CREATOR    VARCHAR(200),          -- Creator email or description
    PROV_DEFINITION VARCHAR(500)           -- Usage notes/definition
);
```

**Key query used by AI Attorney:**
```sql
SELECT ID, CATEGORY_ID, FORM_TYPE, FORM_SUB_TYPE, RISK_LEVEL, 
       PRI_PARTY, PROV_DESC, 
       CAST(HTML_DATA as varchar(max)) as HTML_DATA,
       PROV_CREATOR, PROV_DEFINITION
FROM dbo.PROV_REPOSITORY 
WHERE FORM_TYPE = @FormType
ORDER BY CATEGORY_ID, RISK_LEVEL DESC, ID
```

### 2. `dbo.FORM_TYPES` (45 rows in test)

Document type lookup table.

```sql
CREATE TABLE dbo.FORM_TYPES (
    FORM_TYPE       CHAR(5) PRIMARY KEY,   -- e.g. 'NDA  ', 'PSA  '
    FORM_TYPE_DESC  VARCHAR(100)           -- e.g. 'Confidentiality Agreement', 'Purchase and Sale'
);
```

**Form types currently used by AI Attorney:**
| FORM_TYPE | FORM_TYPE_DESC |
|-----------|----------------|
| NDA | Confidentiality Agreement |
| PSA | Purchase and Sale Agreement |
| LEASE | Lease Agreement |
| JV | Joint Venture |
| SRVC | Service Agreement |
| OA | Operating Agreement |
| MANA | Management Agreement |

### 3. `dbo.CAT_DESCRIPTION`

Category lookup table.

```sql
CREATE TABLE dbo.CAT_DESCRIPTION (
    CAT_ID          INT PRIMARY KEY,
    CAT_DESCRIPTION VARCHAR(100)
);
```

**Known categories in use:**
| CAT_ID | Description |
|--------|-------------|
| 0 | (Uncategorized) |
| 1 | Preamble |
| 5 | Recitals |
| 10 | Agreement |
| 15 | Definitions |
| 18 | Exhibits |
| 20 | Body |
| 25 | Miscellaneous |
| 30 | Signature |
| 35 | Schedules |
| 40 | Defined Terms |

### 4. Additional tables for document save (optional)

These are only needed if testing the "Save to SeedJura" feature:

```sql
-- User-project access control
CREATE TABLE SeedJuraSecurity.USER_PROJECT_REL (
    USER_ID     INT,
    PROJECT_ID  INT
);

-- Projects
CREATE TABLE dbo.PROJECT (
    ID              INT PRIMARY KEY,
    PROJECT_NAME    VARCHAR(200),
    CLIENT_ID       INT
);

-- Document storage (for save endpoint)
CREATE TABLE dbo.CLIENT_FORM_DEF (
    ID              INT PRIMARY KEY
    -- Additional columns as needed
);
```

## API Endpoints the AI Attorney Calls

The .NET API (`SeedJuraAPI`) runs on port 8082 and serves:

| Endpoint | Purpose |
|----------|---------|
| `GET /api/provisions?form_type=NDA&user_id=1` | Get clauses for document analysis |
| `GET /api/form-types` | List all document types |
| `GET /api/categories` | List provision categories |
| `GET /api/health` | Health check (returns provisions count) |
| `GET /api/user/{userId}/projects` | User's accessible projects |
| `POST /api/documents/save` | Save redlined document back |

## Connection String

The API expects a SQL Server connection. Update `seedjura_api/appsettings.json`:

```json
{
  "ConnectionStrings": {
    "SeedJuraTech": "Server=YOUR_SERVER;Database=SeedJuraTech;User Id=YOUR_USER;Password=YOUR_PASSWORD;TrustServerCertificate=True;"
  }
}
```

## What Happens if the Database is Unavailable

The AI Attorney has a fallback chain:
1. **Primary**: Calls the .NET API on port 8082 (which queries SQL Server)
2. **Fallback**: If the API is unreachable, uses the local SQLite file at `delivery/ai_attorney_standalone/provisions.db`

For accurate testing, ensure the .NET API is running and connected to the real database.

## Testing Steps

1. Verify the `PROV_REPOSITORY` table has provisions for the form types you want to test (at minimum: NDA, PSA)
2. Update the connection string in `seedjura_api/appsettings.json` to point to the real database
3. Run `bash start_services.sh` to start both services
4. Open http://localhost:8081 in browser
5. Upload a document and verify the correct provisions load (check the job status for `clauses_count`)

## Data Validation Query

Run this against the production database to verify the required data exists:

```sql
-- Check provisions exist for key form types
SELECT FORM_TYPE, COUNT(*) as provision_count 
FROM dbo.PROV_REPOSITORY 
WHERE FORM_TYPE IN ('NDA  ', 'PSA  ', 'LEASE')
GROUP BY FORM_TYPE;

-- Check form_types table
SELECT COUNT(*) FROM dbo.FORM_TYPES;

-- Check category descriptions exist
SELECT COUNT(*) FROM dbo.CAT_DESCRIPTION;
```

If any of these return 0, the database needs to be populated before testing.
