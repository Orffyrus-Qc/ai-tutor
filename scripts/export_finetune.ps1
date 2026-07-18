# Export fine-tune corpus + build Ollama Modelfile bridge
# Usage: .\scripts\export_finetune.ps1

$ErrorActionPreference = "Stop"
$base = "http://localhost:8090"

Write-Host "Building Modelfile + train.jsonl ..." -ForegroundColor Cyan
$r = Invoke-RestMethod -Method POST "$base/finetune/build-modelfile"
$r | ConvertTo-Json -Depth 4

Write-Host ""
Write-Host "Host paths (Docker volume W:\ai-tutor\data\finetune):" -ForegroundColor Green
Write-Host "  W:\ai-tutor\data\finetune\Modelfile"
Write-Host "  W:\ai-tutor\data\finetune\train.jsonl"
Write-Host ""
Write-Host "Create specialized Ollama model (prompt bake-in bridge):" -ForegroundColor Yellow
Write-Host "  ollama create ai-tutor-techcrafters -f W:\ai-tutor\data\finetune\Modelfile"
Write-Host "  Then set OLLAMA_MODEL=ai-tutor-techcrafters in .env and recreate tutor-core"
Write-Host ""
Write-Host "Full LoRA: use train.jsonl with Unsloth / Axolotl / llama-factory, then import GGUF to Ollama."
