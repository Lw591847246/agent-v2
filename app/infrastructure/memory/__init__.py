# app/infrastructure/memory/__init__.py
"""知识库基础设施：入库（dispatcher）+ 检索（recall）+ 删除（delete）。

分层：
  api/upload_controller  → dispatcher.submit()  [系统动作，非阻塞]
  skills/knowledge_recall → recall_service.recall()  [用户意图]
"""