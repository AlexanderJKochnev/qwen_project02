```text
app/
├─worker.py
├─test_bench.py
├─middleware/
│ └─auth_middleware.py
├─rawdata_arq_worker.py
├─tools/
│ ├─clear_search_triggers.sql
│ ├─drop_search_triggers.py
│ ├─vector_pending_tasksk.py
│ ├─gen_search_triggers.prev.py
│ ├─search_content_listener.py
│ ├─fill_search_content.py
│ ├─README.md
│ └─gen_search_triggers.py
├─debug_file2.py
├─inspect01.py
├─.DS_Store
├─debug_file.py
├─create_superuser.py
├─core/
│ ├─routers/
│ │ ├─search_router.py
│ │ ├─translate_router.py
│ │ ├─__init__.py
│ │ ├─laya_router.py
│ │ ├─mixin_router.py
│ │ └─base.py
│ ├─config/
│ │ ├─database/
│ │ │ ├─db_sync.py
│ │ │ ├─vllm_async.py
│ │ │ ├─seaweed_async.py
│ │ │ ├─redis_async.py
│ │ │ ├─__init__.py
│ │ │ ├─db_mongo.py
│ │ │ ├─laya_async.py
│ │ │ ├─db_async.py
│ │ │ ├─ollama_async.py
│ │ │ ├─db_config.py
│ │ │ ├─click_async.py
│ │ │ ├─bekko_client.py
│ │ │ ├─openai_async.py
│ │ │ └─httpx_async.py
│ │ ├─__init__.py
│ │ ├─project_config.py
│ │ ├─custom_types.py
│ │ └─routes_whitelist.py
│ ├─security.py
│ ├─__init__.py
│ ├─utils/
│ │ ├─print_schemas.py
│ │ ├─image_processor.py
│ │ ├─image_utils.py
│ │ ├─json_validator.py
│ │ ├─pydantic_key_extractor.py
│ │ ├─pillow_generator_old.py
│ │ ├─background_tasks.py
│ │ ├─watermark.py
│ │ ├─color_palette.py
│ │ ├─ahocorasick.py
│ │ ├─fts_tokenizer.py
│ │ ├─print_model.py
│ │ ├─pillow_generator.py
│ │ ├─pydantic_utils.py
│ │ ├─rembg_import.py
│ │ ├─vector_tmp_fill.py
│ │ ├─__init__.py
│ │ ├─pymorphy.py
│ │ ├─logger_decorators.py
│ │ ├─string_converters.py
│ │ ├─alchemy_utils.py
│ │ ├─morphology.py
│ │ ├─exception_handler.py
│ │ ├─reindexation.py
│ │ ├─translation_utils.py
│ │ ├─io_utils.py
│ │ ├─morphology3.py
│ │ ├─converters.py
│ │ ├─headers.py
│ │ ├─email_sender.py
│ │ ├─common_utils.py
│ │ ├─image_webp.py
│ │ ├─benchmarks.py
│ │ ├─hashes.py
│ │ ├─ollama_utils.py
│ │ ├─image_utils2.py
│ │ └─decorators.py
│ ├─repositories/
│ │ ├─laya_repository.py
│ │ ├─array_repository.py
│ │ ├─chunk_repository.py
│ │ ├─watermark_repository.py
│ │ ├─__init__.py
│ │ ├─seaweed_repository.py
│ │ ├─search_repository.py
│ │ ├─vllm_repository.py
│ │ ├─sqlalchemy_repository.py
│ │ ├─search_unaccent_repository.py
│ │ └─clickhouse_repository.py
│ ├─types.py
│ ├─models/
│ │ ├─vector_tmp.py
│ │ ├─mixins.py
│ │ ├─__init__.py
│ │ ├─base_model.py
│ │ └─image_mixin.py
│ ├─schemas/
│ │ ├─translate_schema.py
│ │ ├─api_mixin.py
│ │ ├─__init__.py
│ │ ├─laya_schema.py
│ │ ├─image_mixin.py
│ │ ├─dataclasses.py
│ │ └─base.py
│ ├─hash_norm.py
│ ├─exceptions.py
│ ├─enum.py
│ └─services/
│   ├─laya_service.py
│   ├─translate_service2.py
│   ├─service.py
│   ├─seaweed_service.py
│   ├─translate_service3.py
│   ├─vllm_service_manager.py
│   ├─__init__.py
│   ├─array_service.py
│   ├─translate_service.py
│   ├─search_service.py
│   ├─click_service.py
│   ├─raw_sql.py
│   ├─background_service.py
│   └─chimera_service.py
├─onnx/
│ └─u2net.onnx
├─auth/
│ ├─routers/
│ │ ├─auth.py
│ │ ├─user.py
│ │ └─__init__.py
│ ├─service.py
│ ├─models.py
│ ├─__init__.py
│ ├─schemas.py
│ ├─utils.py
│ ├─repository.py
│ └─dependencies.py
├─fill_wordhash.py
├─admin/
│ ├─auth.py
│ ├─middle.py
│ ├─create_superuser.py
│ ├─config.py
│ ├─__init__.py
│ ├─core.py
│ ├─route_finder.py
│ ├─site.py
│ └─views.py
├─__init__.py
├─mongodb/
│ ├─service.py
│ ├─models.py
│ ├─__init__.py
│ ├─debug_service.py
│ ├─utils.py
│ ├─debug_migration.py
│ ├─debug_service_fixed.py
│ ├─router.py
│ ├─repository.py
│ └─migration.py
├─service_registry.py
├─preact/
│ ├─core/
│ │ ├─__init__.py
│ │ └─router.py
│ ├─delete/
│ │ ├─__init__.py
│ │ └─router.py
│ ├─read/
│ │ ├─__init__.py
│ │ └─router.py
│ ├─__init__.py
│ ├─get/
│ │ ├─__init__.py
│ │ └─router.py
│ ├─handbook/
│ │ ├─__init__.py
│ │ └─router.py
│ ├─patch/
│ │ ├─__init__.py
│ │ └─router.py
│ ├─handbook_page/
│ │ ├─__init__.py
│ │ └─router.py
│ └─create/
│   ├─__init__.py
│   └─router.py
├─tools2/
│ └─scripts.py
├─support/
│ ├─clickhouse/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─README.md
│ │ ├─router.py
│ │ └─repository.py
│ ├─sweetness/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─field_keys/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─tasting/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─router.py
│ │ ├─repository.py
│ │ └─schema.py
│ ├─producer/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─category/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─frap/
│ │ ├─service.py
│ │ ├─repository,py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ └─router.py
│ ├─seaweeds/
│ │ ├─__init__.py
│ │ └─router.py
│ ├─parcel/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─source/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─vintage/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─template/
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─__init__.py
│ ├─vllm/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─readme.md
│ │ ├─schemas.py
│ │ ├─dataclasses.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─varietal/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─parser/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─utils/
│ │ │ ├─html_parser.py
│ │ │ └─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─orchestrator.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─README.md
│ ├─region/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─item/
│ │ ├─service.py
│ │ ├─router_item_view.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router_item_image.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─superfood/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─food/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─api/
│ │ ├─service.py
│ │ ├─contract.md
│ │ ├─router.py
│ │ └─repository.py
│ ├─subcategory/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─ollama/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─subregion/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─lwin/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─merging/
│ │ ├─service.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─migration/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ ├─country/
│ │ ├─service.py
│ │ ├─__init__.py
│ │ ├─model.py
│ │ ├─schemas.py
│ │ ├─router.py
│ │ └─repository.py
│ └─drink/
│   ├─service.py
│   ├─drink_varietal_schema.py
│   ├─drink_food_service.py
│   ├─__init__.py
│   ├─model.py
│   ├─schemas.py
│   ├─drink_food_schema.py
│   ├─drink_varietal_repo.py
│   ├─router.py
│   ├─repository.py
│   ├─drink_food_repo.py
│   └─drink_varietal_service.py
├─exceptions.py
├─robots.txt
├─main.py
├─worker.py.old
├─benchmark_cli.py
├─migration/
│ ├─script.py.mako
│ ├─env.py
│ └─README
├─gemma_translator/
└─dependencies.py
```
