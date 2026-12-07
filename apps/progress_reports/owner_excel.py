"""Text-only workbook for the exact synthetic owner projection."""
from io import BytesIO

from xlsxwriter import Workbook
from xlsxwriter.exceptions import XlsxWriterException


CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class OwnerWorkbookUnavailable(Exception):
    pass


def build_owner_workbook(*,title:str,summary:str)->bytes:
    try:
        with BytesIO() as output:
            with Workbook(output,{
                "in_memory":True,"strings_to_formulas":False,
                "strings_to_urls":False,"strings_to_numbers":False,
            }) as book:
                book.set_properties({"title":"تقرير تقدم"})
                sheet=book.add_worksheet("تقرير التقدم")
                sheet.right_to_left()
                sheet.set_column("A:A",18)
                sheet.set_column("B:B",65)
                label=book.add_format({"align":"right","reading_order":2,"bold":True})
                value=book.add_format({"align":"right","reading_order":2,"text_wrap":True,"valign":"top"})
                for row,(name,text) in enumerate((("العنوان",title),("الملخص",summary))):
                    if sheet.write_string(row,0,name,label)!=0 or sheet.write_string(row,1,text,value)!=0:
                        raise OwnerWorkbookUnavailable
            return output.getvalue()
    except (OSError,XlsxWriterException) as exc:
        raise OwnerWorkbookUnavailable from exc
