# zigpy_telink (прототип адаптера для Яндекс Станции Макс B91)

Минимальный прототип `zigpy.application.ControllerApplication` поверх TCP-моста `socket://<station-ip>:8888` (`/odm/bin/zb_bridge`).

## Поддерживаемые команды
* `0x0045` → `0x8045`: чтение локальной сети (`panId`, `extPanId`, `shortAddr`, `ieee`)
* `0x0007` + `0x0001`: установка канала и формирование сети
* `0x0034`: `permit_ncp` (`Mgmt_Permit_Joining_req`)
* `0x0901` → `0x8901`: отправка APS/ZCL/ZDO-пакетов
* `0x8902` → `packet_received`: входящие ZCL-пакеты с `lqi` и `rssi`
* `0x8043` / `0x8015` → `handle_join`: подключение новых устройств
* `0x0035`: `remove_device`

## Запуск проверки (после `pip install zigpy`)
```python
import asyncio
from zigpy_telink import TelinkControllerApplication

async def main():
    app = await TelinkControllerApplication.new(
        config={
            "device": {"path": "socket://<station-ip>:8888"},
            "database_path": "zigbee.db",
        },
        auto_form=True,
    )
    await app.permit(60)
    await asyncio.sleep(60)
    await app.shutdown()

asyncio.run(main())
```
