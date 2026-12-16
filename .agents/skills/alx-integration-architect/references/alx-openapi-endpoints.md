# anyLogistix Server 3.4.6 OpenAPI 端点速查

> 数据来源：`software/extracted/openapi.json`（OpenAPI `3.1.0`，共 412 个路径）。所有路径均挂载在基础前缀 `/api/v1` 之下。

## 一、官方 `/open/*` 开放接口分组（共 78 项）

### 项目与场景管理（`/open/project/*`, `/open/scenario/*`）（8）

| 方法 | 路径（相对 `/api/v1`） | `operationId` | 说明 |
| :--- | :--- | :--- | :--- |
| `GET` | `/open/project/close` | `closeProject` | Closes the currently open project. |
| `GET` | `/open/project/list` | `getProjects_1` | Returns a list of projects that the user has access to. |
| `GET` | `/open/project/open` | `openProject` | Opens project with identifier `var:projectId`. |
| `GET` | `/open/project/open-by-name` | `findAndOpenProjectByName` | Opens project with name `projectName`. |
| `DELETE` | `/open/scenario` | `removeScenarioById` | Deletes a scenario. |
| `POST` | `/open/scenario/copy` | `copyScenario` | Asynchronously copies or clones the scenario with identifier `var:scenarioId`. |
| `POST` | `/open/scenario/copySynchronously` | `copyScenarioSynchronously` | Synchronously copies or clones the scenario with identifier `var:scenarioId`. |
| `GET` | `/open/scenario/list` | `getScenarios_1` | Returns a list of scenarios for the project with identifier `var:projectId`. |

### 数据导入（`/open/import/*`）（10）

| 方法 | 路径（相对 `/api/v1`） | `operationId` | 说明 |
| :--- | :--- | :--- | :--- |
| `POST` | `/open/import/import-cancel` | `importCancel` | Cancels scenario import job. |
| `POST` | `/open/import/import-database` | `importDatabase` | Imports scenarios from the list `var:sourceScenarioNameList` from an external database. |
| `POST` | `/open/import/import-database-existing` | `importDatabaseExisting` | Imports scenario `var:sourceScenarioName` from an external database into existing scenario. |
| `POST` | `/open/import/import-excel` | `importExcel` | Asynchronously imports scenario from excel file. |
| `POST` | `/open/import/import-excel-existing` | `importExcelExisting` | Asynchronously imports scenario from excel file into existing scenario. |
| `POST` | `/open/import/import-scenario` | `importScenario` | Synchronously imports scenario from excel file. |
| `POST` | `/open/import/import-scenario-existing` | `importScenarioExisting` | Synchronously imports scenario from excel file into existing scenario. |
| `GET` | `/open/import/import-status` | `getImportStatus` | Returns scenario import status. |
| `POST` | `/open/import/scenarios-available-for-import` | `getScenariosFromImportedDatabase` | Returns a list of scenarios available for import in the imported database. |
| `GET` | `/open/import/table-metas` | `getTablesMeta` | Returns a list of meta information for tables. |

### 实验验证、执行与结果提取（`/open/experiments/*`）（25）

| 方法 | 路径（相对 `/api/v1`） | `operationId` | 说明 |
| :--- | :--- | :--- | :--- |
| `GET` | `/open/experiments/chart-graph-data` | `getExperimentRunResultChartGraphData` | Returns graph data for the chart with identifier `var:chartId`. |
| `GET` | `/open/experiments/chart-table-data` | `getExperimentRunResultChartTableData` | Returns table data for the chart with identifier `var:chartId`. |
| `GET` | `/open/experiments/charts` | `getExperimentRunResultPageCharts` | Returns charts on the statistics page with the identifier `var:pageId`. |
| `POST` | `/open/experiments/comparison-result` | `getComparisonResultData` | Returns comparison result data. |
| `GET` | `/open/experiments/dashboard-page` | `getExperimentDashboardPage` | Returns statistic page with the given `var:pageName` for the result of experiment run. |
| `GET` | `/open/experiments/dashboard-pages` | `getExperimentDashboardPages` | Returns statistics pages for the result of experiment run. |
| `GET` | `/open/experiments/experiment` | `getExperiment` | Returns an experiment of a given type available for a given scenario. |
| `GET` | `/open/experiments/export-page` | `exportDashboardPage` | Returns an Excel representation of the dashboard page with id `var:pageId`. |
| `GET` | `/open/experiments/get-run-configuration` | `getExperimentRunConfiguration` | Returns experiment settings. |
| `GET` | `/open/experiments/list` | `getExperiments_1` | Returns a list of experiments available for a given scenario. |
| `POST` | `/open/experiments/options` | `getExperimentOptions` | Returns a list of possible values for various experiment options. |
| `GET` | `/open/experiments/pages` | `getExperimentRunResultPages` | Returns statistics pages for the result of experiment run. |
| `GET` | `/open/experiments/result` | `getExperimentRunResult` | Returns all the results of the specific experiment run. |
| `GET` | `/open/experiments/result-options` | `getExperimentRunResultOptions` | Returns options for the result of experiment run. |
| `GET` | `/open/experiments/results` | `getExperimentRunsForScenario` | Returns the results of experiment runs for scenario. |
| `GET` | `/open/experiments/run` | `runExperiment` | Starts the experiment asynchronously. |
| `GET` | `/open/experiments/run-synchronously` | `runExperimentSynchronously` | Starts the experiment synchronously. |
| `GET` | `/open/experiments/statistics-list` | `getStatisticsConfigurations` | Returns a list of available statistics. |
| `GET` | `/open/experiments/status` | `getExperimentStatus` | Returns the experiment status. |
| `GET` | `/open/experiments/stop` | `stopExperiment` | Stops the experiment. |
| `POST` | `/open/experiments/update-run-configuration` | `updateExperimentRunConfiguration` | Updates experiment settings. |
| `GET` | `/open/experiments/validation-errors` | `getValidationErrors` | Returns validation errors. |
| `GET` | `/open/experiments/validation-status` | `getScenarioValidationStatus` | Returns the validation status of the scenario. |
| `GET` | `/open/experiments/validation-warnings` | `getValidationWarnings` | Returns validation warnings. |
| `POST` | `/open/experiments/variation-result` | `getVariationResultData_1` | Returns variation result data. |

### 最后一公里优化 LMO（`/open/lmo/*`）（13）

| 方法 | 路径（相对 `/api/v1`） | `operationId` | 说明 |
| :--- | :--- | :--- | :--- |
| `GET` | `/open/lmo/milk-runs-result` | `exportLastMileOptimizationMilkRunsResultsPage` | Exports the dashboard `Milk Runs` page to an Excel file. |
| `POST` | `/open/lmo/milk-runs-update` | `addLastMileOptimizationMilkRunsToScenario` | Adds the generated milk runs (that are selected) to the `Milk Runs` table. |
| `POST` | `/open/lmo/milk-runs-update/check` | `selectLastMileOptimizationMilkRunInMilkRunsTable` | Selects the record containing the defined milk run record that must be added to the `Milk Runs` table. To add the selected milk run(s) to the `Milk Runs` table call the `func:addLastMileOptimizationMilkRunsToScenario` method. |
| `POST` | `/open/lmo/milk-runs-update/data` | `getLastMileOptimizationMilkRunsTableData` | Returns the list with the generated milk runs. |
| `POST` | `/open/lmo/milk-runs-update/uncheck` | `deselectLastMileOptimizationMilkRunInMilkRunsTable` | Deselects the defined milk run record to skip it when adding other (selected) milk runs to the `Milk Runs` table after calling the `func:addLastMileOptimizationMilkRunsToScenario` method. |
| `POST` | `/open/lmo/orders/check` | `selectLastMileOptimizationOrderInOrdersTable` | Selects the record containing the defined order making it part of the problem the optimizer will be solving. |
| `POST` | `/open/lmo/orders/data` | `getLastMileOptimizationOrdersTableData` | Returns the data from the Preview Orders table. |
| `POST` | `/open/lmo/orders/uncheck` | `deselectLastMileOptimizationOrderInOrdersTable` | Deselects the defined order record to exclude it from the problem the optimizer will be solving. |
| `GET` | `/open/lmo/scheduled-orders-result` | `exportLastMileOptimizationShipmentsResultsPage` | Exports the dashboard `Shipments Table` page to an Excel file. |
| `POST` | `/open/lmo/scheduled-orders-update` | `addLastMileOptimizationShipmentsToScenario` | Adds the generated shipments (that are selected) to the `Shipments` table. |
| `POST` | `/open/lmo/scheduled-orders-update/check` | `selectLastMileOptimizationShipmentInShipmentsTable` | Selects the record containing the defined shipment that must be added to the `Shipments` table. To add the selected shipments to the `Shipments` table call the `func:addLastMileOptimizationShipmentsToScenario` method. |
| `POST` | `/open/lmo/scheduled-orders-update/data` | `getLastMileOptimizationShipmentsTableData` | Returns the list with the generated shipments. |
| `POST` | `/open/lmo/scheduled-orders-update/uncheck` | `deselectLastMileOptimizationShipmentInShipmentsTable` | Deselects the defined shipment record to skip it when adding other (selected) shipments to the `Shipments` table after calling the `func:addLastMileOptimizationShipmentsToScenario` method. |

### 结果转换与参数变体（`/open/convert/*`, `/open/variations/*`）（18）

| 方法 | 路径（相对 `/api/v1`） | `operationId` | 说明 |
| :--- | :--- | :--- | :--- |
| `POST` | `/open/convert/gfa` | `convertGFAResultToScenario` | Converts the GFA result with identifier `var:runId` to a new scenario with type `var:scenarioType`. |
| `GET` | `/open/convert/last-mile-optimization` | `convertLastMileOptimizationResultToScenario_1` | Converts the Last mile optimization result with the defined `var:runId` to a new scenario. |
| `POST` | `/open/convert/no` | `convertNOResultToScenario` | Converts `var:resultOptionId` iteration of the NO result with identifier `var:runId` to a new scenario with type `var:scenarioType`. |
| `POST` | `/open/convert/sse` | `convertSSEResultToScenario` | Converts the Safety stock estimation result with identifier `var:runId` to a new scenario. |
| `GET` | `/open/convert/variation` | `convertVariationResultToScenario_1` | Converts `var:resultOptionId` iteration of the Variation result with identifier `var:runId` to a new scenario. |
| `POST` | `/open/variations` | `createVariableParameter` | Creates a new variable parameter. |
| `POST` | `/open/variations/create-variable-parameter` | `createNewVariableParameter` | Creates a new variable parameter. |
| `DELETE` | `/open/variations/delete-variable-parameter` | `deleteVariableParameter` | Deletes a variation parameter with identifier `var:variationId`. |
| `GET` | `/open/variations/existing-table-data` | `getExistingVariableParameterTableData` | Returns a table data of a variation with the given `var:variationId`. |
| `POST` | `/open/variations/has-selected-data` | `doesVariableParameterHasSelectedData` | Returns whether the variable parameter with identifier `variationId` has the selected data in the table. |
| `GET` | `/open/variations/new-table-data` | `getNewVariableParameterTableData` | Returns a table data of a variation with the given `var:variationId`. |
| `GET` | `/open/variations/object-type` | `getVariableParameterObjectType` | Return a list of object types that have variable parameters. |
| `GET` | `/open/variations/object-types` | `getVariableParameterObjectTypes` | Returns a list of object types that have variable parameters. |
| `GET` | `/open/variations/objects` | `getVariableParameterObjects` | Returns a list of variable parameter objects of the given object type with identifier `var:objectTypeId`. |
| `GET` | `/open/variations/parameters` | `getVariableParameterParameters` | Returns a list of parameters of an object with id `var:objectId` with type with id `var:objectTypeId`. |
| `POST` | `/open/variations/update-table-data-by-index` | `updateExistingVariableParameterTableDataByIndex` | Updates a variation table data by index. |
| `PUT` | `/open/variations/update-variable-parameter` | `updateVariableParameter` | Updates the variation parameter represented by the `var:variation` object. |
| `GET` | `/open/variations/variation-types` | `getVariableParameterVariationTypes` | Returns a list of parameter variation types for a parameter with id `var:parameterId` belonging to an object with id `var:objectId` with a type with id `var:objectTypeId`. |

### 用户与许可占席（`/open/user/*`, `/open/translate`）（4）

| 方法 | 路径（相对 `/api/v1`） | `operationId` | 说明 |
| :--- | :--- | :--- | :--- |
| `GET` | `/open/translate` | `translate` | Returns translation for string `var:stringToBeTranslated`. |
| `GET` | `/open/user` | `getCurrentUser_1` | Gets current user data. |
| `POST` | `/open/user/license/drop` | `dropLicense` | Drops user's license. |
| `POST` | `/open/user/license/pick` | `requestLicense` | Requests a license for the user. |

## 二、关联导入/导出、SDK 下载与许可接口

### `import-controller`（9）

| 方法 | 路径（相对 `/api/v1`） | `operationId` |
| :--- | :--- | :--- |
| `DELETE` | `/import/result/{resultId}/` | `removeResult` |
| `POST` | `/options-multiple/database/scenarios` | `getAvailableScenarioListFromDB` |
| `GET` | `/options-multiple/sheet` | `pages_1` |
| `GET` | `/projects/{projectId}/import/cancel` | `importCancel_1` |
| `POST` | `/projects/{projectId}/scenarios/import/database` | `importNewScenarioFromDatabase` |
| `POST` | `/projects/{projectId}/scenarios/import/excel` | `importNewScenarioFromExcel` |
| `POST` | `/projects/{projectId}/scenarios/import/project` | `importNewScenarioFromProject` |
| `POST` | `/projects/{projectId}/scenarios/{scenarioId}/import/excel` | `importToExistingScenarioFromExcel` |
| `POST` | `/projects/{projectId}/scenarios/{targetScenarioId}/import/database` | `importToExistingScenarioFromDatabase` |

### `export-controller`（6）

| 方法 | 路径（相对 `/api/v1`） | `operationId` |
| :--- | :--- | :--- |
| `POST` | `/external-db/check-connection` | `checkDatabaseConnection` |
| `GET` | `/projects/{projectId}/export/cancel` | `exportCancel` |
| `POST` | `/projects/{projectId}/scenarios/export` | `exportScenarioToExcel` |
| `POST` | `/projects/{projectId}/scenarios/exportdb` | `exportScenarioToDatabase` |
| `POST` | `/scenarios/export/{jobId}/result/{fileName}` | `getExcel` |
| `GET` | `/scenarios/export/{jobId}/save/{fileName}` | `saveExportResultToFile` |

### `open-api-clients-controller`（2）

| 方法 | 路径（相对 `/api/v1`） | `operationId` |
| :--- | :--- | :--- |
| `GET` | `/openapi/download/{fileName}` | `downloadFile` |
| `GET` | `/openapi/list` | `getClients` |

### `license-controller`（14）

| 方法 | 路径（相对 `/api/v1`） | `operationId` |
| :--- | :--- | :--- |
| `POST` | `/license/activation-key` | `submitActivationKey` |
| `GET` | `/license/available` | `isLicenseServerAvailable` |
| `GET` | `/license/count` | `getLicensesCounts` |
| `POST` | `/license/drop` | `dropLicense_1` |
| `POST` | `/license/drop-all` | `dropAllLicenses` |
| `POST` | `/license/drop/users` | `dropLicense_3` |
| `POST` | `/license/drop/{userId}` | `dropLicense_2` |
| `POST` | `/license/license-restrictions` | `getLicenseRestrictions` |
| `GET` | `/license/list` | `getLicenses` |
| `POST` | `/license/request-activation-key` | `requestLicenseKey` |
| `POST` | `/license/server` | `requestServerKey` |
| `GET` | `/license/server-license` | `getServerLicense` |
| `POST` | `/license/server/users` | `requestServerKeys` |
| `POST` | `/license/server/{userId}` | `requestServerKey_1` |
